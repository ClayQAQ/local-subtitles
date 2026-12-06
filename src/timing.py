"""Recheck long Whisper cues against voice activity on the original audio clock."""
from array import array
from _winapi import CreateJunction
import ctypes as ct
import json
from pathlib import Path
import subprocess
import tempfile
import wave


_whisper = Path(__file__).resolve().parent / "whisper"
WHISPER_ENGINE = _whisper / "Vulkan/main64.exe"
VAD_DLL = _whisper / "CPU/whisper64.dll"
if not (WHISPER_ENGINE.is_file() and VAD_DLL.is_file()):
    WHISPER_ENGINE = _whisper / "standalone/whisper-cli.exe"
    VAD_DLL = _whisper / "standalone/whisper.dll"


def cli_models(directory, scratch):
    # Some Windows Whisper binaries use ANSI argv but open filenames as UTF-8.
    # A relative junction keeps the CLI arguments ASCII even under a Chinese user profile.
    if str(directory).isascii():
        return directory
    link = Path(scratch) / "models"
    if not link.exists():
        CreateJunction(str(directory), str(link))
    return Path("models")


class VadSettings(ct.Structure):
    _fields_ = [("threshold", ct.c_float), ("min_speech", ct.c_int), ("min_silence", ct.c_int),
                ("max_speech", ct.c_float), ("pad", ct.c_int), ("overlap", ct.c_float)]


class VadContext(ct.Structure):
    _fields_ = [("threads", ct.c_int), ("gpu", ct.c_bool), ("device", ct.c_int)]


class VoiceActivity:
    def __init__(self, dll, model):
        self.engine = ct.CDLL(str(dll))
        ptr = ct.c_void_p
        def bind(name, result, *args):
            func = getattr(self.engine, "whisper_vad_" + name)
            func.argtypes, func.restype = args, result
            return func
        init = bind("init_from_file_with_params", ptr, ct.c_char_p, VadContext)
        self.segments = bind("segments_from_samples", ptr, ptr, VadSettings, ct.POINTER(ct.c_float), ct.c_int)
        self.count = bind("segments_n_segments", ct.c_int, ptr)
        self.start = bind("segments_get_segment_t0", ct.c_float, ptr, ct.c_int)
        self.end = bind("segments_get_segment_t1", ct.c_float, ptr, ct.c_int)
        self.release = bind("free_segments", None, ptr)
        self.close_ctx = bind("free", None, ptr)
        self.ctx = init(str(model).encode("utf-8"), VadContext(4, False, 0))
        if not self.ctx:
            raise RuntimeError("无法载入语音活动检测模型。")

    def intervals(self, pcm):
        ints = array("h")
        ints.frombytes(pcm)
        values = array("f", (x / 32768.0 for x in ints))
        samples = (ct.c_float * len(values)).from_buffer(values)
        # Each result is on the original 16 kHz audio timeline in centiseconds.
        result = self.segments(self.ctx, VadSettings(.5, 180, 350, 8, 130, 0), samples, len(values))
        if not result:
            raise RuntimeError("无法分析对白时间。")
        try:
            groups = []
            for i in range(self.count(result)):
                start = max(0, round(self.start(result, i) * 10))
                end = min(len(values) // 16, round(self.end(result, i) * 10))
                if end <= start:
                    continue
                if groups and start - groups[-1][1] < 1000 and end - groups[-1][0] <= 9500:
                    groups[-1] = (groups[-1][0], end)
                else:
                    groups.append((start, end))
            return groups
        finally:
            self.release(result)


def refine(cues, lang, wav, engine, model, vad_model, status, beams="3"):
    # Long spans may contain a long pause removed during Whisper's first VAD pass.
    long = [i for i, (start, end, _) in enumerate(cues) if end - start > 11500]
    revised = {}
    if long:
        status(f"正在按原始音轨复核 {len(long)} 条较长字幕的时间码…")
        with tempfile.TemporaryDirectory(prefix="pot-timing-") as scratch, wave.open(str(wav), "rb") as audio:
            if (audio.getframerate(), audio.getnchannels(), audio.getsampwidth()) != (16000, 1, 2):
                raise ValueError("需要 16 kHz 单声道 PCM 音轨。")
            vad = VoiceActivity(VAD_DLL, vad_model)
            files = []
            try:
                for idx in long:
                    start, end, _ = cues[idx]
                    audio.setpos(start * 16)
                    pcm = audio.readframes((end - start) * 16)
                    revised[idx] = []
                    for a, b in vad.intervals(pcm):
                        clip = Path(scratch) / f"clip{len(files)}.wav"
                        with wave.open(str(clip), "wb") as out:
                            out.setparams((1, 2, 16000, 0, "NONE", ""))
                            out.writeframes(pcm[a * 32:b * 32])
                        files.append((clip, idx, start + a, start + b))
            finally:
                vad.close_ctx(vad.ctx)
            for base in range(0, len(files), 80):
                batch = files[base:base + 80]
                args = [engine, "-m", cli_models(model.parent, scratch) / model.name, "-l", lang,
                        "-bs", beams, "-bo", beams, "-sns", "-oj", *[row[0].name for row in batch]]
                result = subprocess.run(args, cwd=scratch, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                        creationflags=subprocess.CREATE_NO_WINDOW)
                if result.returncode:
                    raise RuntimeError("复核字幕时间时语音引擎出错。")
                for clip, idx, offset, limit in batch:
                    data = json.loads(Path(str(clip) + ".json").read_text(encoding="utf-8"))
                    for item in data["transcription"]:
                        a = offset + item["offsets"]["from"]
                        b = min(limit, offset + item["offsets"]["to"])
                        t = item["text"].strip()
                        if b > a and t:
                            revised[idx].append((a, b, t))
    merged = [row for i, cue in enumerate(cues) for row in revised.get(i, [cue])]
    merged.sort(key=lambda item: item[0])
    result = []
    for i, (a, b, text) in enumerate(merged):
        if i + 1 < len(merged):
            b = min(b, merged[i+1][0])
        if b > a:
            result.append((a, b, text))
    return result
