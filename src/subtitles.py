"""Offline Windows subtitle worker for the standalone desktop application."""
import argparse
from array import array
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import ctypes
from functools import lru_cache
import hashlib
import html
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import wave
from urllib import error, request
from timing import VoiceActivity, VAD_DLL, WHISPER_ENGINE, cli_models, refine


ROOT = Path(__file__).resolve().parent
MODEL = ROOT / "models/ggml-large-v3.bin"
ENGINE = WHISPER_ENGINE
VAD = ROOT / "models/silero-v6.bin"
TRANSLATOR = ROOT / "llama/llama-server.exe"
TRANSLATION_MODEL = ROOT / "models/translategemma-12b-it-Q4_K_M.gguf"

TEXT_FORMATS = {".srt", ".ass", ".ssa", ".vtt"}
TEXT_CODECS = {"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text"}
TIME = r"(\d+):(\d{2}):(\d{2})[,.](\d{3})"
INTERVAL = re.compile(TIME + r"\s*-->\s*" + TIME)
ALIASES = dict(eng="en", jpn="ja", jap="ja", kor="ko", zho="zh", chi="zh",
               chs="zh", cht="zh", cmn="zh", fra="fr", fre="fr", ger="de",
               deu="de", spa="es", rus="ru", ita="it", por="pt", ara="ar",
               hin="hi", tha="th", vie="vi", ind="id", may="ms", msa="ms",
               nld="nl", dut="nl", ukr="uk", pol="pl", tur="tr", swe="sv",
               nor="no", dan="da", fin="fi", heb="he", ell="el", ces="cs",
               ron="ro", hun="hu", cat="ca")


def status(message):
    print(message, flush=True)


def media_tool(name):
    path = ROOT / "media" / (name + ".exe")
    if not path.is_file():
        raise RuntimeError(f"应用的 media 文件夹中缺少 {name}.exe。")
    return path


def execute(args):
    result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        detail = result.stderr.decode("utf-8", "replace").strip()[-500:]
        raise RuntimeError(f"{Path(args[0]).name} 处理失败。\n{detail}")
    return result.stdout


def normalize_lang(value):
    value = value.lower().replace("_", "-").split("-")[0]
    return ALIASES.get(value, value if re.fullmatch("[a-z]{2}", value) else "auto")


def infer_language(text, hint):
    if hint != "auto":
        return hint
    if re.search(r"[\u3040-\u30ff]", text):
        return "ja"
    if re.search(r"[\uac00-\ud7af]", text):
        return "ko"
    if len(re.findall(r"[\u4e00-\u9fff]", text)) > max(3, len(text) // 6):
        return "zh"
    return "auto"


def milliseconds(fields):
    hour, minute, second, ms = map(int, fields)
    return ((hour * 60 + minute) * 60 + second) * 1000 + ms


def stamp(ms):
    sec, ms = divmod(ms, 1000)
    minute, sec = divmod(sec, 60)
    hour, minute = divmod(minute, 60)
    return f"{hour:02d}:{minute:02d}:{sec:02d},{ms:03d}"


def read_srt(text):
    cues = []
    for block in re.split(r"\n[ \t]*\n", text.replace("\r", "").strip()):
        match = INTERVAL.search(block)
        if match:
            start = milliseconds(match.groups()[:4])
            end = milliseconds(match.groups()[4:])
            body = re.sub(r"\{\\[^}]*\}|</?(?:b|i|u|font)(?:\s[^>]*)?>", "", block[match.end():], flags=re.I)
            body = html.unescape(body).strip()
            if body and end > start:
                cues.append((start, end, body))
    return cues


def save_srt(path, cues):
    # Stage beside the destination so a cancelled or concurrent job never publishes a partial file.
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".pot-sub-", suffix=".tmp",
                                     mode="w", encoding="utf-8-sig", delete=False) as out:
        temp_path = Path(out.name)
        try:
            for i, (start, end, text) in enumerate(cues, 1):
                out.write(f"{i}\n{stamp(start)} --> {stamp(end)}\n{text}\n\n")
            out.close()
            os.rename(temp_path, path)  # Windows refuses to replace an existing destination.
        finally:
            out.close()
            temp_path.unlink(missing_ok=True)


def install_chinese(primary, original_bytes, translated):
    """Publish a single default Chinese track; keep any displaced user file out of the track list."""
    if not translated:
        raise RuntimeError("没有可以保存的字幕。")
    if original_bytes is None:
        save_srt(primary, translated)
        return
    if primary.read_bytes() != original_bytes:
        raise RuntimeError("原字幕在生成期间发生变化。请重新运行。")
    if read_srt(original_bytes.decode("utf-8-sig", errors="replace")) == translated:
        return
    backup_dir = primary.parent / "字幕备份"
    backup_dir.mkdir(exist_ok=True)
    digest = hashlib.sha256(original_bytes).hexdigest()[:16]
    candidate = backup_dir / f"{primary.stem[:80]}.{digest}.srt"
    if not candidate.exists():
        with tempfile.NamedTemporaryFile(dir=backup_dir, prefix=".pot-sub-", delete=False) as backup:
            temp_backup = Path(backup.name)
            try:
                backup.write(original_bytes)
                backup.close()
                os.rename(temp_backup, candidate)
            finally:
                backup.close()
                temp_backup.unlink(missing_ok=True)
    if candidate.read_bytes() != original_bytes:
        raise RuntimeError("备份内容校验失败，原字幕已保留。")
    new = primary.with_name(".pot-sub-" + secrets.token_hex(12) + ".tmp")
    try:
        save_srt(new, translated)
        if primary.read_bytes() != original_bytes:
            raise RuntimeError("原字幕在生成期间发生变化。请重新运行。")
        os.replace(new, primary)
    finally:
        new.unlink(missing_ok=True)
    status(f"原字幕已备份：{candidate}")


def simplify(text):
    locale_map = ctypes.windll.kernel32.LCMapStringEx
    length = locale_map("zh-CN", 0x02000000, text, len(text.encode("utf-16-le")) // 2, None, 0, None, None, 0)
    if not length:
        return text
    buffer = ctypes.create_unicode_buffer(length + 1)
    locale_map("zh-CN", 0x02000000, text, len(text.encode("utf-16-le")) // 2,
               buffer, length, None, None, 0)
    return buffer.value


@lru_cache(None)
def language_name(lang):
    buf = ctypes.create_unicode_buffer(160)
    if lang != "auto" and ctypes.windll.kernel32.GetLocaleInfoEx(lang, 0x1001, buf, len(buf)):
        return buf.value
    return "source language"


def subtitle_sources(video, streams):
    prefix = video.stem.casefold()
    found = []
    for file in video.parent.iterdir():
        name = file.stem.casefold()
        if file.suffix.lower() not in TEXT_FORMATS or not file.is_file():
            continue
        if name != prefix and not name.startswith(prefix + "."):
            continue
        tokens = re.split(r"[.\s_-]+", name[len(prefix):].strip("."))
        lang = next((v for v in map(normalize_lang, tokens) if v != "auto"), "auto")
        priority = 0 if lang == "zh" else 2 if name == prefix else 3
        found.append((priority, str(file), "0:s:0", lang, file))
    for stream in streams:
        if stream.get("codec_name") in TEXT_CODECS:
            lang = normalize_lang(stream.get("tags", {}).get("language", ""))
            found.append((1 if lang == "zh" else 4, str(video), f"0:{stream['index']}", lang, None))
    return sorted(found, key=lambda s: s[0])


def source_cues(video, streams):
    ffmpeg = media_tool("ffmpeg")
    for _, path, stream, lang, sidecar in subtitle_sources(video, streams):
        for encoding in [None] + (["GB18030", "CP932"] if sidecar else []):
            opts = ["-sub_charenc", encoding] if encoding else []
            try:
                raw = execute([ffmpeg, "-nostdin", "-v", "error", *opts, "-i", path,
                               "-map", stream, "-c:s", "srt", "-f", "srt", "-"])
                cues = read_srt(raw.decode("utf-8-sig"))
            except (RuntimeError, UnicodeError):
                continue
            if cues:
                sample = " ".join(c[2] for c in cues[:100])
                return cues, infer_language(sample, lang), sidecar
    return [], "auto", None


def from_whisper(data, duration_ms=None):
    cues = []
    for item in data["transcription"]:
        start, end = (int(item["offsets"][key]) for key in ("from", "to"))
        if duration_ms is not None:
            end = min(end, duration_ms)
        text = item["text"].strip()
        if end > start >= 0 and text and not re.fullmatch(r"[\s.。…♪🎵]+", text):
            cues.append((start, end, text))
    return cues, normalize_lang(data["result"]["language"])


def audio_parts(wav, temp):
    # Split at the quietest 200 ms near each boundary. All offsets are exact 16 kHz sample counts.
    with wave.open(str(wav), "rb") as audio:
        total = audio.getnframes()
        if total <= 240 * 16000:
            yield wav, 0, total, total
            return
        start = 0
        while start < total:
            end = total
            if total - start > 240 * 16000:
                search = start + 176 * 16000
                audio.setpos(search)
                values = array("h")
                values.frombytes(audio.readframes(8 * 16000))
                quiet = min(range(0, len(values) - 3200 + 1, 1600),
                            key=lambda pos: sum(x*x for x in values[pos:pos+3200]))
                end = search + quiet + 1600
            part = temp / "part.wav"
            audio.setpos(start)
            with wave.open(str(part), "wb") as out:
                out.setparams((1, 2, 16000, 0, "NONE", ""))
                out.writeframes(audio.readframes(end-start))
            yield part, start, end, total
            start = end


def recognize_part(wav, lang, temp, duration_ms):
    if duration_ms > 60_000:
        return recognize_voiced(wav, lang, temp)
    # Short clean clips can be decoded together to preserve conversational context.
    try:
        return recognize_short(wav, lang, temp, duration_ms)
    except (RuntimeError, subprocess.TimeoutExpired):
        return recognize_voiced(wav, lang, temp)


def recognize_voiced(wav, lang, temp):
    with wave.open(str(wav), "rb") as audio:
        pcm = audio.readframes(audio.getnframes())
    vad = VoiceActivity(VAD_DLL, VAD)
    try:
        intervals = vad.intervals(pcm)
    finally:
        vad.close_ctx(vad.ctx)
    if not intervals:
        return [], lang
    cues = []
    languages = {}
    with tempfile.TemporaryDirectory(dir=temp, prefix="voice-") as folder:
        clips = []
        for i, (a,b) in enumerate(intervals):
            path = Path(folder) / f"voice{i}.wav"
            with wave.open(str(path), "wb") as out:
                out.setparams((1, 2, 16000, 0, "NONE", ""))
                out.writeframes(pcm[a*32:b*32])
            clips.append(path)
        # A single model load covers all voice intervals in this part.
        args = [ENGINE, "-m", cli_models(MODEL.parent, folder) / MODEL.name, "-l", lang, "-bs", "5", "-bo", "5",
                "-sns", "-oj", *[clip.name for clip in clips]]
        result = subprocess.run(args, cwd=folder, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                timeout=240, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode:
            raise RuntimeError("分段语音识别失败。" + result.stderr.decode("utf-8","replace")[-400:])
        for clip, (a,b) in zip(clips, intervals):
            data = json.loads(Path(str(clip)+".json").read_text(encoding="utf-8"))
            rows, detected = from_whisper(data, b-a)
            cues.extend((a+begin, a+end, text) for begin,end,text in rows)
            if rows:
                languages[detected] = languages.get(detected, 0) + sum(end-begin for begin,end,_ in rows)
    return cues, max(languages, key=languages.get) if lang == "auto" and languages else lang


def recognize_short(wav, lang, temp, duration_ms):
    beams = "5"
    models = cli_models(MODEL.parent, temp)
    args = [ENGINE, "-m", models / MODEL.name, "-f", wav.name, "-l", lang, "--vad", "-vm", models / VAD.name,
            "-vt", "0.55", "-vspd", "250", "-vsd", "400", "-vp", "150", "-vmsd", "28",
            "-sns", "-bs", beams, "-bo", beams, "-ml", "36",
            "-oj", "-of", "speech", "-pp"]
    result = temp / "speech.json"
    result.unlink(missing_ok=True)
    proc = subprocess.run(args, cwd=temp, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=60,
                          creationflags=subprocess.CREATE_NO_WINDOW)
    if proc.returncode:
        raise RuntimeError(f"语音识别失败（{proc.returncode:#x}）。")
    if not result.is_file():
        raise RuntimeError("语音引擎未返回识别结果。")
    cues, lang = from_whisper(json.loads(result.read_text(encoding="utf-8")), duration_ms)
    cues = refine(cues, lang, wav, ENGINE, MODEL, VAD, status, beams=beams)
    return cues, lang


def transcribe(video, streams, duration_ms, temp, language):
    audio = [s for s in streams if s["codec_type"] == "audio"]
    if not audio:
        raise RuntimeError("视频没有音轨，也没有可翻译的文本字幕。")
    selected = max(audio, key=lambda s: s.get("disposition", {}).get("default", 0))
    lang = language if language != "auto" else normalize_lang(selected.get("tags", {}).get("language", ""))
    wav = temp / "audio.wav"
    status("正在提取音轨…")
    execute([media_tool("ffmpeg"), "-nostdin", "-v", "error", "-i", str(video),
             "-map", f"0:{selected['index']}", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)])
    status("正在识别对白…")
    cues = []
    for part, start, end, total in audio_parts(wav, temp):
        if end <= start:
            continue
        offset = start // 16
        rows, detected = recognize_part(part, lang, temp, (end-start+15)//16)
        if rows and lang == "auto":
            lang = detected
        for a,b,t in rows:
            limit = min(offset+b, (end+15)//16)
            if duration_ms is not None:
                limit = min(limit, duration_ms)
            if offset+a < limit:
                cues.append((offset+a, limit, t))
        status(f"语音识别 {100 * end // total}%")
    if not cues:
        raise RuntimeError("未识别到可生成字幕的对白。")
    return cues, lang


@contextmanager
def local_translator(temp, model=TRANSLATION_MODEL):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    key = secrets.token_hex(24)
    base = f"http://127.0.0.1:{port}"
    local = request.build_opener(request.ProxyHandler({}))
    log = temp / "translation-engine.log"
    args = [TRANSLATOR, "-m", model.name, "--offline", "--host", "127.0.0.1",
            "--port", str(port), "--api-key", key, "--no-webui", "-ngl", "99",
            "-c", "8192", "-np", "4", "--threads", "6"]
    with log.open("wb") as output, subprocess.Popen(args, cwd=model.parent, stdout=output, stderr=output,
                                                    creationflags=subprocess.CREATE_NO_WINDOW) as proc:
        try:
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError("翻译引擎启动失败。\n" + log.read_text(encoding="utf-8", errors="replace")[-650:])
                try:
                    with local.open(base + "/health", timeout=2) as resp:
                        if resp.status == 200:
                            break
                except (OSError, error.URLError):
                    pass
                time.sleep(.25)
            else:
                raise RuntimeError("翻译引擎启动超时。")
            def call(payload):
                headers = {"Content-Type": "application/json", "Authorization": "Bearer " + key}
                req = request.Request(base + "/completion", json.dumps(payload).encode(), headers)
                with local.open(req, timeout=180) as resp:
                    return json.load(resp)
            yield call
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait()


def dialogue_groups(cues):
    group = []
    chars = 0
    for cue in cues:
        if group and (len(group) >= 5 or chars + len(cue[2]) > 330 or cue[0] - group[-1][1] > 3000):
            yield group
            group, chars = [], 0
        group.append(cue)
        chars += len(cue[2])
    if group:
        yield group


def spoken_translation(body, original):
    text = simplify(body)
    if re.search(r"[：:]", original):
        return text
    # Some models turn conversations into scripts even when the input has no speaker labels.
    role = (r"(?:说话[者人]|发言[者人]|声音|男声|女声|男性|女性|男人|女人|男子|女子|"
            r"男|女|店员|售货员|服务员|顾客|客人|店主|老板|主持人|采访者|受访者|旁白|[A-Z])(?:[一二三四甲乙丙丁0-9ＡＢ]?)")
    return re.sub(r"(^|[\s。！？!?])[(（【\[]?" + role + r"[)）】\]]?\s*[：:]\s*", r"\1", text).strip()


def translate(cues, lang, temp):
    if lang == "zh":
        return [(s, e, simplify(t)) for s, e, t in cues]
    source = language_name(lang)
    prefix = (f"<start_of_turn>user\nYou are a professional {source} ({lang}) to Simplified Chinese (zh-Hans) "
              f"translator. Your goal is to accurately convey the meaning and nuances of the original {source} "
              "text while adhering to Simplified Chinese grammar, vocabulary, and cultural sensitivities.\n"
              f"Produce only the Simplified Chinese translation, without any additional explanations or commentary. "
              f"Please translate the following {source} text into Simplified Chinese:\n\n\n")
    status(f"正在本机翻译成简体中文，共 {len(cues)} 条字幕…")
    with local_translator(temp) as call, ThreadPoolExecutor(4) as pool:
        def one(text):
            content = text.replace("<start_of_turn>", "").replace("<end_of_turn>", "")
            if not any(ch.isalnum() for ch in content):
                return content.strip() or "…"
            prompts = [prefix + "Translate only the spoken words. Do not add speaker labels or stage directions.\n\n" + content,
                       f"Translate this {source} subtitle into Simplified Chinese. Preserve spoken "
                       f"interjections and names. Output one Chinese subtitle only.\n\n{content}"]
            if lang == "ja":
                prompts.append("把下面这句日语译为一句自然的简体中文电影字幕。俗语和引号内的词也要译出意思，"
                               "人名用汉字音译。只写中文字幕，不加日文、罗马字或解释。\n\n" + content)
            for attempt, instruction in enumerate(prompts):
                prompt = instruction if attempt == 0 else "<start_of_turn>user\n" + instruction
                result = call({"prompt": prompt + "<end_of_turn>\n<start_of_turn>model\n",
                               "temperature": 0 if attempt == 0 else .25, "seed": 47,
                               "repeat_penalty": 1.06 + attempt * .13,
                               "n_predict": 256 + attempt * 256, "cache_prompt": True,
                               "stop": ["<end_of_turn>", "<start_of_turn>"]})
                body = result["content"].strip()
                if body and not result.get("truncated") and result.get("stop_type") != "limit":
                    if lang == "ja" and re.search(r"[ぁ-んァ-ヶ]", body):
                        if attempt == 0:
                            prompts[1] += "\nUse Chinese transliterations for names; output no Japanese kana."
                        continue
                    body = re.sub(r"([啊哦嗯哈呃唔呀诶哎])(?:[，、,。\s]*\1){4,}", r"\1，\1……", body)
                    return spoken_translation(body, text)
            raise RuntimeError("有一句对白未得到完整译文，请重新生成。")

        def group_translation(group):
            if len(group) > 1:
                numbered = "\n".join(f"[{i}] " + " ".join(t.split()) for i, (_, _, t) in enumerate(group, 1))
                numbered = numbered.replace("<start_of_turn>", "").replace("<end_of_turn>", "")
                prompt = (f"<start_of_turn>user\nYou are a professional {source} to Simplified Chinese "
                          "subtitle translator. Translate this conversation using the neighboring lines "
                          "to resolve references. Render natural spoken dialogue, preserving who did what "
                          "to whom, questions and tone. Translate only what was said. Never insert speaker "
                          "labels, inferred occupations, stage directions or explanations. "
                          "Keep exactly one output line per input line, with its original [number]. "
                          "Output only numbered Simplified Chinese lines.\n\n" + numbered +
                          "<end_of_turn>\n<start_of_turn>model\n")
                result = call({"prompt": prompt, "temperature": 0, "n_predict": 900, "cache_prompt": True,
                               "repeat_penalty": 1.06, "stop": ["<end_of_turn>", "<start_of_turn>"]})
                rows = [line.strip() for line in result["content"].splitlines() if line.strip()]
                matches = [re.fullmatch(r"\[(\d+)\]\s*(\S.*)", line) for line in rows]
                if (not result.get("truncated") and result.get("stop_type") != "limit" and
                        len(matches) == len(group) and
                        all(m and int(m[1]) == i for i, m in enumerate(matches, 1)) and
                        all(not (re.search(r"(?:^|\s)[\u4e00-\u9fff]{1,8}[：:]", m[2]) and
                                 not re.search(r"[：:]", cue[2])) and
                            not (lang == "ja" and re.search(r"[ぁ-んァ-ヶ]", m[2]))
                            for m, cue in zip(matches, group))):
                    return [(a, b, spoken_translation(m[2], t)) for (a, b, t), m in zip(group, matches)]
            # A model can merge dialogue lines. Fall back to per-cue translation with original timings.
            return [(a, b, one(t)) for a, b, t in group]

        translated = []
        for group in pool.map(group_translation, dialogue_groups(cues)):
            translated.extend(group)
            status(f"翻译进度 {len(translated)}/{len(cues)}")
        return translated


def make_subtitles(video, language="auto"):
    if not video.is_file():
        raise RuntimeError("找不到要处理的视频文件。")
    primary = video.with_suffix(".srt")
    probe = json.loads(execute([media_tool("ffprobe"), "-v", "error", "-show_streams",
                                "-show_format", "-of", "json", str(video)]))
    streams = probe["streams"]
    duration = probe.get("format", {}).get("duration")
    duration_ms = round(float(duration) * 1000) if duration and duration != "N/A" else None
    with tempfile.TemporaryDirectory(prefix="pot-sub-") as scratch:
        temp = Path(scratch)
        original_bytes = primary.read_bytes() if primary.is_file() else None
        if any(s.get("codec_type") == "audio" for s in streams):
            cues, lang, sidecar = [], language, None
            status("高精度模式：从原始音轨重新识别对白…")
        else:
            cues, lang, sidecar = source_cues(video, streams)
        if cues:
            status("已读取现有文本字幕。")
            if sidecar == primary and lang == "zh" and all(t == simplify(t) for _, _, t in cues):
                status(f"已有简体中文字幕：{primary.name}")
                return primary
        else:
            cues, lang = transcribe(video, streams, duration_ms, temp, language)
        translated = translate(cues, lang, temp)
        install_chinese(primary, original_bytes, translated)
        status(f"已生成简体中文字幕：{primary.name}")
        return primary


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("video", type=Path)
    parser.add_argument("--language", default="auto")
    # Previous launchers supplied a quality flag. Both legacy spellings use the same models.
    parser.add_argument("--quality", choices=("standard", "accurate"), help=argparse.SUPPRESS)
    parser.add_argument("--wait-start", action="store_true")
    opts = parser.parse_args()
    video = opts.video.resolve()
    if opts.wait_start and sys.stdin.readline().strip() != "start":
        return 1
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = ctypes.c_void_p
    name = "Local\\PotPlayerSubtitles." + hashlib.sha256(str(video).casefold().encode()).hexdigest()
    lock = k32.CreateMutexW(None, False, name)
    exists = ctypes.get_last_error() == 183
    try:
        if not lock:
            raise ctypes.WinError(ctypes.get_last_error())
        if exists:
            raise RuntimeError("这个视频已经在生成字幕。")
        for model in (MODEL, TRANSLATION_MODEL):
            if not model.is_file():
                raise RuntimeError(f"本地模型文件缺失：{model.name}")
        output = make_subtitles(video, normalize_lang(opts.language))
        status("RESULT\t" + str(output))
        return 0
    except (Exception, KeyboardInterrupt) as exc:
        status("已中止。" if isinstance(exc, KeyboardInterrupt) else f"未完成：{exc}")
        return 1
    finally:
        if lock:
            k32.CloseHandle(ctypes.c_void_p(lock))


if __name__ == "__main__":
    raise SystemExit(main())
