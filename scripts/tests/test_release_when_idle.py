"""The server-side wait before a release (12.11): never during a recording or a job."""

from datetime import UTC, datetime, timedelta

from release_when_idle import Watch

MEETING = "00000000-0000-4000-8000-000000000001"
T0 = datetime(2026, 12, 30, 17, 0, tzinfo=UTC)


def line(minute: float, text: str) -> str:
    return (T0 + timedelta(minutes=minute)).strftime("%Y-%m-%dT%H:%M:%S.123456789Z ") + text


def job(minute: float, name: str, stage: str, what: str) -> str:
    return line(
        minute, f"x INFO smriti_worker.runner: job {name} stage={stage} attempt=1/3: {what}"
    )


def summarizing(minute: float, meeting: str = MEETING) -> str:
    return line(minute, f"x INFO smriti_worker.summarize: summarizing {meeting} (9 lines) with m")


DONE = [
    job(0, "a", "summarize", "started"),
    summarizing(0.1),
    job(2, "a", "summarize", "succeeded"),
    job(2, "b", "evaluate_summary", "started"),
    job(4, "b", "evaluate_summary", "succeeded"),
]


def why(lines: list[str], minute: float) -> str | None:
    watch = Watch(MEETING)
    watch.read("\n".join(lines))
    return watch.waiting_for(T0 + timedelta(minutes=minute))


def test_releases_once_the_checked_summary_is_there_and_all_is_quiet() -> None:
    assert why(DONE, 5) == "a job has just ended"
    assert why(DONE, 8) is None


def test_another_meetings_summary_does_not_count() -> None:
    other = [x.replace(MEETING, MEETING[:-1] + "2") for x in DONE]
    assert why(other, 30) == "the meeting's summary has not been started"


def test_an_earlier_check_does_not_count_for_a_new_summary() -> None:
    assert why([*DONE, summarizing(6)], 30) == "the meeting's summary is not checked yet"


def test_waits_for_running_jobs_also_after_a_retry() -> None:
    again = [
        *DONE,
        job(5, "c", "diarize", "started"),
        job(6, "c", "diarize", "retry scheduled"),
        job(7, "c", "diarize", "started"),
    ]
    assert why(again, 60) == "1 job(s) running"


def test_waits_while_somebody_records_or_a_worker_transcribes() -> None:
    chunk = line(
        20, 'INFO: 1.2.3.4:0 - "PUT /api/conversations/x/tracks/mic/chunks/7 HTTP/1.1" 200'
    )
    assert why([*DONE, chunk], 29) == "somebody is or was just recording"
    assert why([*DONE, chunk], 31) is None
    begins = line(
        20, 'INFO: 1.2.3.4:0 - "POST /api/conversations/x/recording/consent HTTP/1.1" 200'
    )
    assert why([*DONE, begins], 21) == "somebody is or was just recording"
    beat = line(20, 'INFO: 1:0 - "POST /api/worker/transcription/jobs/x/heartbeat HTTP/1.1" 200')
    assert why([*DONE, beat], 21) == "a meeting is being transcribed"
    idle = line(20, 'INFO: 1:0 - "POST /api/worker/transcription/claim HTTP/1.1" 204')
    assert why([*DONE, idle], 21) is None


def test_reading_the_same_log_twice_changes_nothing() -> None:
    watch = Watch(MEETING)
    watch.read("\n".join(DONE))
    watch.read("\n".join(DONE[2:]))
    assert watch.waiting_for(T0 + timedelta(minutes=8)) is None
