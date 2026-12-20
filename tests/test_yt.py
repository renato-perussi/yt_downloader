from __future__ import annotations

import pytest
import yt_dlp

from app import yt
from tests.helpers import make_fake_ydl, make_format, make_raw


def test_validate_accepts_watch_and_short():
    assert yt.validate_youtube_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ").startswith(
        "https://"
    )
    assert yt.validate_youtube_url("https://youtu.be/dQw4w9WgXcQ").startswith("https://")
    assert yt.validate_youtube_url("https://www.youtube.com/shorts/dQw4w9WgXcQ").startswith(
        "https://"
    )


def test_validate_rejects_non_youtube():
    with pytest.raises(ValueError):
        yt.validate_youtube_url("https://vimeo.com/123")


def test_sanitize_filename():
    assert yt.sanitize_filename('Meu Vídeo: teste/01?*<>|"', max_len=80) == "Meu Vdeo teste01"
    assert yt.sanitize_filename("   ", max_len=80) == "video"


def test_format_duration():
    assert yt.format_duration(65) == "1:05"
    assert yt.format_duration(3665) == "1:01:05"
    assert yt.format_duration(None) == "--:--"


def test_build_download_command_video(ffmpeg_available):
    url = "https://www.youtube.com/watch?v=abc"
    cmd = yt.build_download_command(url, "22", False)
    assert "--no-playlist" in cmd
    assert "--ignore-config" in cmd
    assert "yt_dlp" in cmd
    # posições exatas: o valor de -f é o seletor com merge e o de -o é stdout ("-")
    assert cmd[cmd.index("-f") + 1] == "22+bestaudio/best"
    assert cmd[cmd.index("-o") + 1] == "-"
    assert cmd[-1] == url


def test_build_download_command_video_calls_ensure_ffmpeg(monkeypatch):
    """Ruling: ensure_ffmpeg é chamado para vídeo também (merge precisa)."""
    called = []
    monkeypatch.setattr(yt.shutil, "which", lambda name: called.append(1) or "/usr/bin/ffmpeg")
    yt.build_download_command("https://www.youtube.com/watch?v=abc", "22", False)
    assert called, "ensure_ffmpeg must be called for video (merge requires ffmpeg)"


def test_build_download_command_video_ffmpeg_missing(monkeypatch):
    """Sem ffmpeg, build_download_command de vídeo levanta RuntimeError (fail-fast)."""
    monkeypatch.setattr(yt.shutil, "which", lambda name: None)
    with pytest.raises(RuntimeError, match="ffmpeg"):
        yt.build_download_command("https://www.youtube.com/watch?v=abc", "22", False)


def test_build_download_command_rejects_injection():
    with pytest.raises(ValueError):
        yt.build_download_command("https://www.youtube.com/watch?v=abc", "22; rm -rf /", False)


def test_get_info_normalizes_mocked(monkeypatch):
    raw = make_raw(
        formats=[
            {
                "format_id": "22",
                "ext": "mp4",
                "resolution": "720p",
                "filesize": 60000000,
                "vcodec": "avc1",
                "acodec": "mp4a",
            },
            {
                "format_id": "140",
                "ext": "m4a",
                "abr": 128,
                "filesize": 5000000,
                "vcodec": "none",
                "acodec": "mp4a",
            },
        ]
    )
    monkeypatch.setattr("yt_dlp.YoutubeDL", make_fake_ydl(payload=raw))
    info = yt.get_info("https://www.youtube.com/watch?v=abc123")
    assert info["id"] == "abc123"
    assert info["duration_str"] == "1:05"
    assert len(info["formats"]) == 2
    # kind exato: format 22 tem vcodec != none (video), format 140 tem vcodec none (audio)
    assert info["formats"][0]["kind"] == "video"
    assert info["formats"][1]["kind"] == "audio"
    assert info["formats"][0]["format_id"] == "22"
    assert info["formats"][0]["ext"] == "mp4"
    assert info["formats"][0]["resolution"] == "720p"
    assert info["formats"][0]["filesize"] == 60000000
    assert info["formats"][1]["abr"] == 128
    assert info["title"] == "Titulo Teste"
    assert info["channel"] == "Canal X"
    assert info["views"] == 1000
    assert info["upload_date"] == "20240101"
    assert info["thumbnail"] == "http://img"
    assert info["duration_sec"] == 65


# --- regressões: contrato de validação e mapeamento de erros ---


def test_validate_rejects_url_without_video_id():
    with pytest.raises(ValueError):
        yt.validate_youtube_url("https://www.youtube.com/watch?v=")
    with pytest.raises(ValueError):
        yt.validate_youtube_url("https://www.youtube.com/shorts/")


def test_validate_rejects_non_http_scheme():
    with pytest.raises(ValueError):
        yt.validate_youtube_url("file:///etc/passwd")


def test_validate_rejects_host_suffix_spoofing():
    with pytest.raises(ValueError):
        yt.validate_youtube_url("https://youtube.com.evil.example/watch?v=dQw4w9WgXcQ")


def test_get_info_rejects_non_youtube_before_touching_network():
    with pytest.raises(ValueError):
        yt.get_info("https://vimeo.com/123")


def test_get_info_maps_private_to_lookup_error(monkeypatch):
    monkeypatch.setattr(
        "yt_dlp.YoutubeDL",
        make_fake_ydl(exc=yt_dlp.utils.DownloadError("ERROR: [youtube] x: Private video.")),
    )
    with pytest.raises(yt.VideoNotFoundError):
        yt.get_info("https://www.youtube.com/watch?v=abc123")


def test_get_info_maps_unavailable_to_lookup_error(monkeypatch):
    monkeypatch.setattr(
        "yt_dlp.YoutubeDL",
        make_fake_ydl(
            exc=yt_dlp.utils.DownloadError("ERROR: [youtube] x: This video is unavailable")
        ),
    )
    with pytest.raises(yt.VideoNotFoundError):
        yt.get_info("https://www.youtube.com/watch?v=abc123")


def test_get_info_maps_age_restricted_to_permission_error(monkeypatch):
    monkeypatch.setattr(
        "yt_dlp.YoutubeDL",
        make_fake_ydl(
            exc=yt_dlp.utils.DownloadError("ERROR: [youtube] x: Sign in to confirm your age.")
        ),
    )
    with pytest.raises(PermissionError):
        yt.get_info("https://www.youtube.com/watch?v=abc123")


def test_get_info_maps_bot_check_to_bot_check_error(monkeypatch):
    """Bot challenge must not be reported as age restriction.

    The YouTube message starts with "Sign in to confirm..." too, so a generic
    "sign in" match would mislabel an IP/rede block as age restriction.
    """
    monkeypatch.setattr(
        "yt_dlp.YoutubeDL",
        make_fake_ydl(
            exc=yt_dlp.utils.DownloadError(
                "ERROR: [youtube] x: Sign in to confirm you're not a bot. "
                "This helps protect our community."
            )
        ),
    )
    with pytest.raises(yt.BotCheckError):
        yt.get_info("https://www.youtube.com/watch?v=abc123")
    assert not issubclass(yt.BotCheckError, PermissionError)


def test_get_info_bot_check_is_not_retried(monkeypatch):
    """Bot check is an IP-level block: fail fast, single extraction attempt."""
    captured = {}
    monkeypatch.setattr(
        "yt_dlp.YoutubeDL",
        make_fake_ydl(
            exc=yt_dlp.utils.DownloadError(
                "ERROR: [youtube] x: Sign in to confirm you're not a bot."
            ),
            captured=captured,
        ),
    )
    with pytest.raises(yt.BotCheckError):
        yt.get_info("https://www.youtube.com/watch?v=abc123")
    assert len(captured["calls"]) == 1


def test_get_info_maps_extractor_error_without_escaping(monkeypatch):
    """ExtractorError NÃO é subclasse de DownloadError: precisa ser mapeado também."""
    assert not issubclass(yt_dlp.utils.ExtractorError, yt_dlp.utils.DownloadError)
    monkeypatch.setattr(
        "yt_dlp.YoutubeDL",
        make_fake_ydl(exc=yt_dlp.utils.ExtractorError("No video formats found!")),
    )
    with pytest.raises(yt.VideoNotFoundError):
        yt.get_info("https://www.youtube.com/watch?v=abc123")


def test_get_info_maps_unknown_error_to_connection_error(monkeypatch):
    monkeypatch.setattr(
        "yt_dlp.YoutubeDL",
        make_fake_ydl(exc=yt_dlp.utils.DownloadError("unable to download webpage: timed out")),
    )
    with pytest.raises(ConnectionError):
        yt.get_info("https://www.youtube.com/watch?v=abc123")


def test_build_download_command_audio_only(ffmpeg_available):
    cmd = yt.build_download_command("https://www.youtube.com/watch?v=abc", "140", True)
    # Audio path: yt-dlp apenas baixa o stream bruto. A conversão MP3 é feita
    # pelo ffmpeg (build_ffmpeg_command). yt-dlp com -o - não executa
    # --extract-audio, por isso removemos as flags do comando.
    assert "--extract-audio" not in cmd
    assert "--audio-format" not in cmd
    assert cmd[cmd.index("-f") + 1] == "140"
    assert cmd[cmd.index("-o") + 1] == "-"
    assert cmd[-1] == "https://www.youtube.com/watch?v=abc"


def test_build_ffmpeg_command_audio():
    """Áudio: transcode M4A→MP3 192k via pipe."""
    cmd = yt.build_ffmpeg_command(audio_only=True)
    assert cmd[0] == "ffmpeg"
    assert "-i" in cmd
    assert cmd[cmd.index("-i") + 1] == "pipe:0"
    assert "-f" in cmd
    assert "mp3" in cmd
    assert "pipe:1" in cmd
    assert "-vn" in cmd


def test_build_ffmpeg_command_video():
    """Vídeo: remux MKV→MP4 fragmentado sem re-encoding (-c copy).

    Fragmentado (-movflags frag_keyframe+empty_moov) porque pipe:1 é
    non-seekable — MP4 tradicional falha com "muxer does not support
    non seekable output".
    """
    cmd = yt.build_ffmpeg_command(audio_only=False)
    assert cmd[0] == "ffmpeg"
    assert cmd[cmd.index("-i") + 1] == "pipe:0"
    assert "-c" in cmd
    assert cmd[cmd.index("-c") + 1] == "copy"
    assert "-f" in cmd
    assert "mp4" in cmd
    assert "-movflags" in cmd
    assert "frag_keyframe+empty_moov" in cmd
    assert "pipe:1" in cmd


def test_build_download_command_rejects_trailing_newline_in_format_id():
    with pytest.raises(ValueError):
        yt.build_download_command("https://www.youtube.com/watch?v=abc", "22\n", False)


def test_ensure_ffmpeg_raises_when_missing(monkeypatch):
    monkeypatch.setattr(yt.shutil, "which", lambda name: None)
    with pytest.raises(RuntimeError):
        yt.ensure_ffmpeg()


# --- round 1: opções de segurança do yt-dlp e URL validada/normalizada ---


def test_get_info_opts_enforce_noplaylist_and_socket_timeout(monkeypatch):
    """noplaylist=True e socket_timeout são invariantes de segurança/robustez."""
    captured: dict = {}
    monkeypatch.setattr(
        "yt_dlp.YoutubeDL",
        make_fake_ydl(payload=make_raw(), captured=captured),
    )
    yt.get_info("https://www.youtube.com/watch?v=abc123")
    opts = captured["opts"]
    assert opts["noplaylist"] is True
    assert opts["skip_download"] is True
    assert opts["quiet"] is True
    assert opts["no_warnings"] is True
    assert opts["socket_timeout"] == yt._SOCKET_TIMEOUT
    assert "extract_flat" not in opts


def test_get_info_passes_validated_and_stripped_url(monkeypatch):
    captured: dict = {}
    monkeypatch.setattr(
        "yt_dlp.YoutubeDL",
        make_fake_ydl(payload=make_raw(), captured=captured),
    )
    yt.get_info("  https://www.youtube.com/watch?v=abc123  ")
    assert captured["url"] == "https://www.youtube.com/watch?v=abc123"


def test_build_download_command_uses_validated_and_stripped_url(ffmpeg_available):
    cmd = yt.build_download_command("  https://www.youtube.com/watch?v=abc  ", "22", False)
    assert cmd[-1] == "https://www.youtube.com/watch?v=abc"


def test_get_info_rejects_empty_video_id(monkeypatch):
    monkeypatch.setattr(
        "yt_dlp.YoutubeDL",
        make_fake_ydl(payload=make_raw(id="")),
    )
    with pytest.raises(yt.VideoNotFoundError):
        yt.get_info("https://www.youtube.com/watch?v=abc123")


def test_video_not_found_is_lookup_error():
    """VideoNotFoundError é subclasse de LookupError de propósito."""
    assert issubclass(yt.VideoNotFoundError, LookupError)


def test_curate_groups_video_by_height_and_hides_unknown_size():
    fmts = [
        make_format("399", "mp4", "1920x1080", 0, 21803317, "video"),
        make_format("137", "mp4", "1920x1080", 0, 10794746, "video"),
        make_format("270", "mp4", "1920x1080", 0, None, "video"),
        make_format("136", "mp4", "1280x720", 0, 3162514, "video"),
    ]
    cur = yt._curate_formats(fmts)
    vids = [f for f in cur if f["kind"] == "video"]
    assert len(vids) == 2
    assert vids[0]["format_id"] == "399"
    assert vids[1]["format_id"] == "136"


def test_curate_groups_audio_in_tiers_and_hides_unknown():
    fmts = [
        make_format("251", "webm", "audio only", 141.675, 7192533, "audio"),
        make_format("140", "m4a", "audio only", 129.486, 6574469, "audio"),
        make_format("250", "webm", "audio only", 71.831, 3646726, "audio"),
        make_format("249", "webm", "audio only", 54.01, 2742000, "audio"),
        make_format("233", "mp4", "audio only", None, None, "audio"),
    ]
    cur = yt._curate_formats(fmts)
    auds = [f for f in cur if f["kind"] == "audio"]
    assert [f["format_id"] for f in auds] == ["251", "250", "249"]


# --- round 2: bordas de formatos, validação, sanitização e classificação ---


def test_validate_accepts_embed_http_mobile():
    assert (
        yt.validate_youtube_url("https://www.youtube.com/embed/dQw4w9WgXcQ")
        == "https://www.youtube.com/embed/dQw4w9WgXcQ"
    )
    assert (
        yt.validate_youtube_url("http://www.youtube.com/watch?v=dQw4w9WgXcQ")
        == "http://www.youtube.com/watch?v=dQw4w9WgXcQ"
    )
    assert (
        yt.validate_youtube_url("https://m.youtube.com/watch?v=dQw4w9WgXcQ")
        == "https://m.youtube.com/watch?v=dQw4w9WgXcQ"
    )


def test_validate_rejects_empty_ids_for_shorts_embed_and_short_link():
    for bad in (
        "https://www.youtube.com/shorts/",
        "https://www.youtube.com/embed/",
        "https://youtu.be/",
        "https://youtu.be/ab",
    ):
        with pytest.raises(ValueError):
            yt.validate_youtube_url(bad)


def test_sanitize_filename_truncates_and_rstrips():
    assert yt.sanitize_filename("abcdefgh ij", max_len=9) == "abcdefgh"
    assert yt.sanitize_filename("abcdefghij", max_len=4) == "abcd"


def test_sanitize_filename_only_symbols_falls_back_to_video():
    assert yt.sanitize_filename("!!!@@@###/?") == "video"


def test_format_duration_handles_non_numeric_and_negative():
    assert yt.format_duration("abc") == "--:--"
    assert yt.format_duration("65") == "1:05"
    assert yt.format_duration(-5) == "0:00"


@pytest.mark.parametrize(
    ("abr", "expected"),
    [
        (None, "baixa"),
        (0, "baixa"),
        (59.9, "baixa"),
        (60, "media"),
        (119.9, "media"),
        (120, "alta"),
        (141.675, "alta"),
    ],
)
def test_audio_tier_boundaries(abr, expected):
    assert yt._audio_tier(abr) == expected


def test_curate_empty_list():
    assert yt._curate_formats([]) == []


def test_curate_video_accepts_720p_and_unicode_times_and_keeps_best():
    fmts = [
        make_format("a", "mp4", "720p", 0, 100, "video"),
        make_format("b", "mp4", "1280×720", 0, 200, "video"),
        make_format("c", "mp4", "1280x720", 0, 150, "video"),
    ]
    cur = yt._curate_formats(fmts)
    assert [f["format_id"] for f in cur] == ["b"]


def test_curate_video_filters_webm_zero_size_and_invalid_height():
    fmts = [
        make_format("webm", "webm", "1920x1080", 0, 500, "video"),
        make_format("zero", "mp4", "1920x1080", 0, 0, "video"),
        make_format("none", "mp4", "1920x1080", 0, None, "video"),
        make_format("nores", "mp4", None, 0, 500, "video"),
        make_format("audiores", "mp4", "audio only", 0, 500, "video"),
        make_format("ok", "mp4", "1920x1080", 0, 300, "video"),
    ]
    cur = yt._curate_formats(fmts)
    assert [f["format_id"] for f in cur] == ["ok"]


def test_curate_video_sorted_desc_by_height():
    fmts = [
        make_format("360", "mp4", "640x360", 0, 300, "video"),
        make_format("1080", "mp4", "1920x1080", 0, 400, "video"),
        make_format("720", "mp4", "1280x720", 0, 350, "video"),
    ]
    cur = yt._curate_formats(fmts)
    assert [f["format_id"] for f in cur] == ["1080", "720", "360"]


def test_curate_audio_tiebreak_by_filesize_within_tier():
    fmts = [
        make_format("small", "m4a", "audio only", 128, 1000, "audio"),
        make_format("big", "m4a", "audio only", 128, 2000, "audio"),
        make_format("low", "webm", "audio only", 50, 9999, "audio"),
        make_format("zero", "m4a", "audio only", 128, 0, "audio"),
        make_format("noabr", "m4a", "audio only", None, 9999, "audio"),
    ]
    cur = yt._curate_formats(fmts)
    assert [f["format_id"] for f in cur] == ["big", "low"]


def test_curate_audio_sorted_desc_by_abr():
    fmts = [
        make_format("low", "webm", "audio only", 50, 100, "audio"),
        make_format("high", "webm", "audio only", 160, 100, "audio"),
        make_format("mid", "webm", "audio only", 70, 100, "audio"),
    ]
    cur = yt._curate_formats(fmts)
    assert [f["format_id"] for f in cur] == ["high", "mid", "low"]


def test_build_download_command_includes_socket_timeout(ffmpeg_available):
    for audio_only, format_id in ((False, "22"), (True, "140")):
        cmd = yt.build_download_command(
            "https://www.youtube.com/watch?v=abc", format_id, audio_only
        )
        assert cmd[cmd.index("--socket-timeout") + 1] == str(yt._SOCKET_TIMEOUT)
        assert cmd.index("--socket-timeout") < cmd.index("--no-playlist")


@pytest.mark.parametrize(
    ("message", "exc_type", "match"),
    [
        ("Sign in to confirm you're not a bot.", yt.BotCheckError, "anti-bot"),
        ("Private video.", yt.VideoNotFoundError, "privado"),
        ("This video is unavailable", yt.VideoNotFoundError, "indisponível"),
        ("Video not found", yt.VideoNotFoundError, "indisponível"),
        ("This video has been removed", yt.VideoNotFoundError, "indisponível"),
        ("No video formats found!", yt.VideoNotFoundError, "indisponível"),
        ("Sign in to confirm your age.", PermissionError, "restrição de idade"),
        ("age-restricted content", PermissionError, "restrição de idade"),
    ],
)
def test_classify_ydl_error_domain_messages(message, exc_type, match):
    exc = yt._classify_ydl_error(yt_dlp.utils.DownloadError(message))
    assert type(exc) is exc_type
    assert match in str(exc)


@pytest.mark.parametrize(
    "message",
    [
        "HTTP Error 429: Too Many Requests",
        "unable to download webpage: timed out",
        "The read operation timed out",
    ],
)
def test_classify_ydl_error_returns_none_for_retryable(message):
    assert yt._classify_ydl_error(yt_dlp.utils.DownloadError(message)) is None


def test_get_info_retries_retryable_three_times_then_connection_error(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        "yt_dlp.YoutubeDL",
        make_fake_ydl(
            exc=yt_dlp.utils.DownloadError("HTTP Error 429: Too Many Requests"),
            captured=captured,
        ),
    )
    with pytest.raises(ConnectionError):
        yt.get_info("https://www.youtube.com/watch?v=abc123")
    assert len(captured["calls"]) == 3


@pytest.mark.parametrize(
    ("message", "exc_type"),
    [
        ("Private video.", yt.VideoNotFoundError),
        ("This video is unavailable", yt.VideoNotFoundError),
        ("Sign in to confirm your age.", PermissionError),
    ],
)
def test_get_info_domain_errors_are_not_retried(monkeypatch, message, exc_type):
    captured = {}
    monkeypatch.setattr(
        "yt_dlp.YoutubeDL",
        make_fake_ydl(exc=yt_dlp.utils.DownloadError(message), captured=captured),
    )
    with pytest.raises(exc_type):
        yt.get_info("https://www.youtube.com/watch?v=abc123")
    assert len(captured["calls"]) == 1
