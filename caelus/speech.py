"""Render local speech with macOS say or eSpeak NG and play it on the host."""

import asyncio
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import wave
from dataclasses import dataclass
from html import escape
from pathlib import Path

from caelus.localization import CATALOGS, DEFAULT_LOCALE, DisplayLocale

VOICE_CHOICES = ("female", "male")
FOLLOW_DISPLAY = "display"
SPEECH_PAUSE_MS = 10
ESPEAK_WORDS_PER_MINUTE = 155
SAY = Path("/usr/bin/say")


@dataclass(frozen=True)
class SpeechDialect:
    """A language or regional pronunciation and its native voice identifiers."""

    label: str
    apple_locale: str
    espeak_locale: str
    female: tuple[str, ...] = ()
    male: tuple[str, ...] = ()


SPEECH_DIALECTS = {
    "en-US": SpeechDialect("English — United States", "en_US", "en-us", ("Samantha", "Victoria"), ("Reed", "Eddy", "Alex", "Fred")),
    "en-GB": SpeechDialect("English — United Kingdom", "en_GB", "en-gb", ("Serena", "Kate"), ("Daniel",)),
    "en-GB-scotland": SpeechDialect("English — Scotland", "en_SC", "en-gb-scotland", ("Fiona",)),
    "en-029": SpeechDialect("English — Caribbean", "en_029", "en-029"),
    "en-AU": SpeechDialect("English — Australia", "en_AU", "en-au", ("Karen",), ("Lee",)),
    "en-IE": SpeechDialect("English — Ireland", "en_IE", "en-ie", ("Moira",)),
    "es-ES": SpeechDialect("Español — España", "es_ES", "es", ("Mónica", "Monica"), ("Jorge",)),
    "es-419": SpeechDialect("Español — Latinoamérica", "es_MX", "es-419", ("Paulina",), ("Juan",)),
    "fr-FR": SpeechDialect("Français — France", "fr_FR", "fr-fr", ("Audrey", "Aurélie", "Aurelie"), ("Thomas", "Jacques")),
    "fr-BE": SpeechDialect("Français — Belgique", "fr_BE", "fr-be"),
    "fr-CH": SpeechDialect("Français — Suisse", "fr_CH", "fr-ch"),
    "fr-CA": SpeechDialect("Français — Canada", "fr_CA", "fr-ca", ("Amélie", "Amelie", "Flo"), ("Nicolas", "Reed", "Eddy")),
    "de-DE": SpeechDialect("Deutsch — Deutschland", "de_DE", "de", ("Anna", "Petra"), ("Markus", "Yannick")),
    "uk-UA": SpeechDialect("Українська — Україна", "uk_UA", "uk", ("Lesya",)),
    "pt-PT": SpeechDialect("Português — Portugal", "pt_PT", "pt", ("Joana",), ("Joaquim",)),
    "pt-BR": SpeechDialect("Português — Brasil", "pt_BR", "pt-br", ("Luciana",), ("Felipe",)),
    "ar": SpeechDialect("العربية", "ar_001", "ar", (), ("Majed", "Maged")),
    "hi-IN": SpeechDialect("हिन्दी", "hi_IN", "hi", ("Lekha",)),
    "it-IT": SpeechDialect("Italiano", "it_IT", "it", ("Alice",), ("Luca",)),
    "ja-JP": SpeechDialect("日本語", "ja_JP", "ja", ("Kyoko",), ("Otoya",)),
    "nl-NL": SpeechDialect("Nederlands", "nl_NL", "nl", ("Claire",), ("Xander",)),
    "pl-PL": SpeechDialect("Polski", "pl_PL", "pl", ("Zosia",)),
    "zh-Hans-CN": SpeechDialect("普通话", "zh_CN", "cmn", ("Tingting", "Flo"), ("Reed", "Eddy")),
    "id-ID": SpeechDialect("Bahasa Indonesia", "id_ID", "id", ("Damayanti",)),
}
# Canadian French on eSpeak NG generally requires an MBROLA installation.
FALLBACK_DIALECTS = {**CATALOGS, "en": DEFAULT_LOCALE, "fr": "fr-FR", "id": "id-ID"}


def speech_dialect(locale: DisplayLocale) -> str:
    """Resolve the closest supported speech dialect to the saved display locale."""
    if locale.region in SPEECH_DIALECTS and locale.region.split("-")[0] == locale.language.split("-")[0]:
        return locale.region
    return locale.language


def _apple_inventory() -> dict[tuple[str, str], str]:
    installed = {}
    try:
        listing = _run([str(SAY), "-v", "?"], timeout=3)
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        return installed
    for line in listing.splitlines():
        fields = line.partition("#")[0].strip().rsplit(maxsplit=1)
        if len(fields) == 2:
            name, tag = fields
            installed[(tag, name.partition(" (")[0])] = name
    return installed


def _espeak_inventory(executable: str, data_args: list[str]) -> dict[str, str]:
    try:
        listing = _run([executable, *data_args, "--voices"], timeout=3)
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        return {}
    return {fields[1].lower(): fields[4] for fields in map(str.split, listing.splitlines()[1:])
            if len(fields) >= 5 and not fields[4].startswith(("mb/", "!v/"))}


def _voice_candidates(dialect, voice, apple, espeak, *, fallback=False):
    base = dialect.split("-")[0]
    dialects = (dialect, FALLBACK_DIALECTS[base]) if fallback else (dialect,)
    for selected in dict.fromkeys(dialects):
        spec = SPEECH_DIALECTS[selected]
        names = spec.female if voice == "female" else spec.male
        if selected != DEFAULT_LOCALE:
            names += ("Flo", "Shelley", "Sandy") if voice == "female" else ("Reed", "Eddy", "Rocko")
        for name in dict.fromkeys(names):
            if installed := apple.get((spec.apple_locale, name)):
                yield "macOS say", installed
        if native := espeak.get(spec.espeak_locale):
            # Aliases whose names differ from the native file can drop the variant.
            identifier = spec.espeak_locale if native.rsplit("/", 1)[-1].lower() == spec.espeak_locale else native
            variant = "m2" if voice == "male" else "f2"
            yield "eSpeak NG", f"{identifier}+{variant}"


def speech_dialect_options(follow_dialect: str) -> dict[str, dict[str, str]]:
    """Report available engines, including only installed eSpeak dialects outside macOS."""
    is_macos = platform.system() == "Darwin"
    executable = _espeak_executable()
    apple = _apple_inventory() if is_macos else {}
    espeak = _espeak_inventory(executable, _espeak_data_args(executable)) if executable else {}
    options = {}
    for value in (FOLLOW_DISPLAY, *SPEECH_DIALECTS):
        engines = {}
        for voice in VOICE_CHOICES:
            candidate = next(_voice_candidates(
                follow_dialect if value == FOLLOW_DISPLAY else value, voice, apple, espeak,
                fallback=value == FOLLOW_DISPLAY,
            ), None)
            if candidate:
                engines[voice] = candidate[0]
        if is_macos or engines or value == FOLLOW_DISPLAY:
            options[value] = engines
    return options


def _run(command: list[str], *, text: bytes | None = None, timeout: int = 15) -> str:
    result = subprocess.run(
        command, input=text, capture_output=True, timeout=timeout,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", errors="replace").strip()[-300:])
    return result.stdout.decode("utf-8", errors="replace")


def _render_say(text: str, voice_name: str, output: Path) -> bytes:
    source = output.with_suffix(".txt")
    source.write_text(text, encoding="utf-8")
    _run([str(SAY), "-v", voice_name, "--file-format=WAVE", "--data-format=LEI16",
          "-f", str(source), "-o", str(output)])
    return _read_audio(output)


def _espeak_executable() -> str | None:
    found = shutil.which("espeak-ng")
    if found:
        return found
    if os.name == "nt":
        candidates = [Path(os.environ[key]) / "eSpeak NG/espeak-ng.exe"
                      for key in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)") if os.environ.get(key)]
    elif platform.system() == "Darwin":
        candidates = [Path("/opt/homebrew/bin/espeak-ng"), Path("/usr/local/bin/espeak-ng")]
    else:
        return None
    return next((str(path) for path in candidates if path.is_file()), None)


def _espeak_data_args(executable: str) -> list[str]:
    directory = Path(executable).parent
    return [f"--path={directory}"] if os.name == "nt" and (directory / "espeak-ng-data").is_dir() else []


def _read_audio(output: Path) -> bytes:
    if output.stat().st_size > 8_000_000:
        raise ValueError("Announcement audio exceeds the size limit.")
    with wave.open(str(output), "rb") as clip:
        if not clip.getnframes() or not clip.readframes(1):
            raise ValueError("Speech engine produced empty audio.")
    return output.read_bytes()


def render_speech(text: str | list[str], dialect: str, voice: str) -> tuple[bytes, str]:
    """Render one or more spoken items to a WAV using the host's speech engines."""
    parts = [part.strip() for part in ([text] if isinstance(text, str) else text) if part.strip()]
    if voice not in VOICE_CHOICES or not parts:
        raise ValueError("Select Female or Male for voice.")
    if dialect not in SPEECH_DIALECTS:
        raise ValueError("Choose a supported speech language or dialect.")
    executable = _espeak_executable()
    data_args = _espeak_data_args(executable) if executable else []
    apple = _apple_inventory() if platform.system() == "Darwin" else {}
    espeak = _espeak_inventory(executable, data_args) if executable else {}
    with tempfile.TemporaryDirectory(prefix="caelus-speech-") as directory:
        output = Path(directory) / "speech.wav"
        errors = []
        for engine, name in _voice_candidates(dialect, voice, apple, espeak, fallback=True):
            try:
                if engine == "macOS say":
                    # Keep embedded commands in configured names and provider text literal.
                    spoken = f" [[slnc {SPEECH_PAUSE_MS}]] ".join(
                        part.translate(str.maketrans("[]", "［］")) for part in parts
                    )
                    return _render_say(spoken, name, output), engine
                spoken = f' <break time="{SPEECH_PAUSE_MS}ms"/> '.join(escape(part, quote=False) for part in parts)
                _run([executable, *data_args, "-s", str(ESPEAK_WORDS_PER_MINUTE), "-v", name,
                      "-m", "-w", str(output), "--stdin"], text=spoken.encode("utf-8"))
                return _read_audio(output), engine
            except (OSError, EOFError, RuntimeError, ValueError, subprocess.TimeoutExpired, wave.Error) as exc:
                errors.append(f"{engine} ({name}): {exc}")
                output.unlink(missing_ok=True)
    raise RuntimeError("; ".join(errors) or "Install eSpeak NG or a matching macOS voice on the Caelus host.")


async def play_on_host(audio: bytes) -> None:
    """Play one clip on the host with bounded, cancellable playback."""
    system = platform.system()
    with tempfile.TemporaryDirectory(prefix="caelus-play-") as directory:
        output = Path(directory) / "speech.wav"
        output.write_bytes(audio)
        if system == "Darwin":
            players = [["/usr/bin/afplay", str(output)]]
        elif system == "Windows":
            players = [[sys.executable, "-c", "import sys,winsound; winsound.PlaySound(sys.argv[1], winsound.SND_FILENAME)", str(output)]]
        else:
            players = [[program, str(output)] for name in ("paplay", "aplay") if (program := shutil.which(name))]
        if not players:
            raise RuntimeError("Install paplay or aplay for scheduled playback on this Caelus host.")
        with wave.open(str(output), "rb") as clip:
            timeout = clip.getnframes() / clip.getframerate() + 10
        for command in players:
            try:
                process = await asyncio.create_subprocess_exec(
                    *command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            except OSError:
                continue
            try:
                if await asyncio.wait_for(process.wait(), timeout) == 0:
                    return
            except TimeoutError:
                pass
            finally:
                if process.returncode is None:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                    await process.wait()
    raise RuntimeError("Scheduled audio could not play on the Caelus host. Check its audio output.")
