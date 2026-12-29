"""10.75: separating speakers with voiceprints. Tones stand in for voices."""

import uuid

import numpy as np

from smriti_worker import voice_windows as vw

A, B = uuid.UUID(int=1), uuid.UUID(int=2)
TONES = {200: [1.0, 0, 0, 0], 400: [0, 1.0, 0, 0], 800: [0, 0, 1.0, 0], 1600: [0, 0, 0, 1.0]}


def tone(freq: int, ms: int, level: float = 0.3) -> np.ndarray:
    t = np.arange(ms * 16) / 16000
    return (level * 32767 * np.sin(2 * np.pi * freq * t)).astype(np.int16)


def embed(pcm: np.ndarray) -> list[float]:
    """A mix of the voices in the audio, by energy."""
    power = np.abs(np.fft.rfft(pcm.astype(np.float64))) ** 2
    at = np.fft.rfftfreq(len(pcm), 1 / 16000)
    share = [power[np.abs(at - f) < 40].sum() for f in TONES]
    return (np.sqrt(share) / (np.linalg.norm(np.sqrt(share)) or 1)).tolist()


def room(*parts: tuple[int, int]) -> np.ndarray:
    return np.concatenate([tone(f, ms) for f, ms in parts])


def test_windows_split_two_enrolled_people_and_leave_guests_to_clustering() -> None:
    pcm = room((200, 6000), (400, 5000), (800, 6000), (200, 4000), (1600, 5000))
    length = len(pcm) // 16
    o = vw.Options(window_ms=1500, threshold=0.6, margin=0.1)
    prints = {A: TONES[200], B: TONES[400]}
    windows = vw.score_windows(pcm, [(0, length)], prints, embed, o.window_ms, o.hop_ms)
    turns, people = vw.separate(
        pcm, [(0, length)], windows, embed, o, cuts=[6000, 11000, 17000, 21000]
    )
    # Five stretches, four voices: A's two are one voice, each guest is their own.
    assert len({w for *_, w in turns}) == 4
    assert set(people.values()) == {A, B}
    number = {u: n for n, u in people.items()}

    def at(ms: int) -> int:
        return next(w for s, e, w in turns if s <= ms < e)

    assert at(3000) == at(19000) == number[A]
    assert at(8500) == number[B]
    assert at(14000) not in people and at(23000) not in people
    assert at(14000) != at(23000)


def test_nobody_is_given_an_unclear_window() -> None:
    pcm = room((800, 5000))
    windows = vw.score_windows(pcm, [(0, 5000)], {A: TONES[200], B: TONES[400]}, embed, 1500, 500)
    turns, people = vw.separate(pcm, [(0, 5000)], windows, embed, vw.Options(threshold=0.5))
    assert people == {}
    assert {w for *_, w in turns} == {0}


def test_the_same_score_for_two_people_is_not_clear() -> None:
    windows = [vw.Window(0, 2000, {A: 0.8, B: 0.75})]
    frames, _ = vw.clear_people(windows, [(0, 2000)], 2000, vw.Options(margin=0.1))
    assert set(frames[:20]) == {-1}


def test_without_voiceprints_everything_is_clustered() -> None:
    pcm = room((200, 4000), (400, 4000))
    turns, people = vw.separate(pcm, [(0, 8000)], [], embed, vw.Options(), cuts=[4000])
    assert people == {} and len({w for *_, w in turns}) == 2


def test_short_islands_are_dropped_and_short_gaps_bridged() -> None:
    o = vw.Options(min_island_ms=700, bridge_ms=1500)
    frames = np.array([0] * 20 + [-1] * 10 + [0] * 20 + [1] * 3 + [0] * 10 + [-1] * 30)
    assert vw.tidy(frames, o).tolist() == [0] * 63 + [-1] * 30


def test_smoothing_never_crosses_a_speaker_change() -> None:
    mean = np.array([[1.0]] * 10 + [[0.0]] * 10)
    got = vw.smooth(mean, np.ones(20), [10], 100)
    assert got[:10].ravel().tolist() == [1.0] * 10 and got[10:].ravel().tolist() == [0.0] * 10


def test_even_loudness_lifts_quiet_speech_only_inside_the_stretches() -> None:
    quiet, loud = tone(200, 4000, 0.01), tone(400, 4000, 0.3)
    silence = np.full(1000 * 16, 5, dtype=np.int16)
    pcm = np.concatenate([quiet, silence, loud])
    out = vw.even_loudness(pcm, [(0, 4000), (5000, 9000)])
    rms = lambda x: float(np.sqrt((x.astype(np.float64) ** 2).mean()))  # noqa: E731
    assert rms(out[: 3 * 16000]) > 5 * rms(pcm[: 3 * 16000])
    assert abs(rms(out[6 * 16000 :]) / rms(pcm[6 * 16000 :]) - 1) < 0.05
    assert np.abs(out).max() <= 0.96 * 32767
    assert vw.even_loudness(pcm, []) is pcm


def test_a_phone_like_microphone_shows_in_the_bandwidth() -> None:
    from smriti_worker.key_audio import bandwidth_hz

    g = np.random.default_rng(1)
    noise = g.normal(size=16000 * 20) * 30
    wide = noise.copy()
    wide[16000 * 8 :] += g.normal(size=16000 * 12) * 3000
    spectrum = np.fft.rfft(wide - noise)
    spectrum[np.fft.rfftfreq(len(wide), 1 / 16000) > 3400] = 0
    phone = noise + np.fft.irfft(spectrum, len(wide))
    assert bandwidth_hz(wide.astype(np.int16)) == 8000
    assert 3000 <= bandwidth_hz(phone.astype(np.int16)) <= 3750
    assert bandwidth_hz(np.zeros(100, dtype=np.int16)) == 0
