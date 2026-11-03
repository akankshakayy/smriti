"""The LLM tunnel script: reading the server from .env (both spellings), never
showing the password, and the `make dev` warning."""

from pathlib import Path

import pytest

import llm_tunnel
from llm_tunnel import Server, TunnelError, check_message, load_server, parse_env, read_password


def test_parses_plain_and_spaced_lines() -> None:
    text = "# comment\nA=1\nB = two words \n\nexport C='q'\nnot a line\nA=ignored\n"

    assert parse_env(text) == {"a": "1", "b": "two words", "c": "q"}


@pytest.mark.parametrize(
    "text",
    [
        "LLM_SERVER_HOST=h.example\nLLM_SERVER_PORT=2222\nLLM_SERVER_USER=u\n",
        "hostname = h.example\nport = 2222\nUsername = u\n",
    ],
)
def test_server_from_either_spelling(text: str) -> None:
    assert load_server(text) == Server("h.example", 2222, "u", has_password=False)


def test_port_defaults_to_22_and_must_be_a_number() -> None:
    assert load_server("LLM_SERVER_HOST=h\nLLM_SERVER_USER=u\n").port == 22
    with pytest.raises(TunnelError, match="not a number"):
        load_server("LLM_SERVER_HOST=h\nLLM_SERVER_USER=u\nLLM_SERVER_PORT=x\n")


def test_missing_host_is_an_error() -> None:
    with pytest.raises(TunnelError, match="LLM_SERVER_HOST"):
        load_server("LLM_SERVER_USER=u\n")


def test_password_is_kept_out_of_the_server_object() -> None:
    text = "LLM_SERVER_HOST=h\nLLM_SERVER_USER=u\nPassword = s3cr@t=x\n"
    server = load_server(text)

    assert server.has_password
    assert "s3cr" not in repr(server) and "s3cr" not in str(server)
    assert read_password(text) == "s3cr@t=x"  # only `askpass` reads it, for ssh


def test_askpass_writes_only_the_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    env = tmp_path / ".env"
    env.write_text("LLM_SERVER_PASSWORD=pw\n")
    monkeypatch.setattr(llm_tunnel, "ENV_FILE", env)

    assert llm_tunnel.main(["llm_tunnel.py", "askpass"]) == 0
    assert capsys.readouterr().out == "pw"


def test_password_is_never_on_the_ssh_command_line() -> None:
    server = Server("h", 22, "u", has_password=True)

    assert "pw" not in " ".join(llm_tunnel.ssh_base(server))
    env = llm_tunnel.ssh_env(server)
    assert env["SSH_ASKPASS"].endswith("llm_askpass.sh")
    assert env["SSH_ASKPASS_REQUIRE"] == "force"


def test_dev_warning() -> None:
    server = Server("h", 22, "u", has_password=False)

    assert check_message(None, up_now=False, local_answers=True) is None  # no server: local LLM
    assert check_message(server, up_now=True, local_answers=True) is None
    local = check_message(server, up_now=False, local_answers=True)
    assert local is not None and "local LLM" in local
    nothing = check_message(server, up_now=False, local_answers=False)
    assert nothing is not None and "nothing answers" in nothing
