# pyright: basic
from pathlib import Path

from guide.dotenv import load_dotenv, parse_dotenv


def test_parse_dotenv() -> None:
    text = """
# comment
GUIDE_HEAD=openai
export GUIDE_PORT = 9000
GUIDE_HEAD_MODEL=google/gemini-2.5-flash  # inline comment
QUOTED="a # not a comment"
SINGLE='x y'
bad line
"""
    assert parse_dotenv(text) == {
        "GUIDE_HEAD": "openai",
        "GUIDE_PORT": "9000",
        "GUIDE_HEAD_MODEL": "google/gemini-2.5-flash",
        "QUOTED": "a # not a comment",
        "SINGLE": "x y",
    }


def test_load_dotenv_does_not_override(tmp_path: Path) -> None:
    f = tmp_path / ".env"
    f.write_text("A=from_file\nB=from_file\n", encoding="utf-8")
    env = {"A": "already"}
    assert load_dotenv(f, env) == f
    assert env == {"A": "already", "B": "from_file"}


def test_load_dotenv_missing_and_env_file_var(tmp_path: Path) -> None:
    assert load_dotenv(tmp_path / "nope", {}) is None
    f = tmp_path / "custom.env"
    f.write_text("\ufeffX=1\n", encoding="utf-8")
    env = {"GUIDE_ENV_FILE": str(f)}
    assert load_dotenv(environ=env) == f
    assert env["X"] == "1"
