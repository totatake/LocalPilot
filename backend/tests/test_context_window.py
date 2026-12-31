from app.config import Settings
from app.tools.files import read_file


def _s(**kw):
    return Settings(_env_file=None, **kw)


def test_legacy_defaults_when_window_unknown():
    s = _s()
    assert s.context_scale == 1
    assert s.effective_compress_char_threshold == 24000
    assert s.effective_command_tail_lines == s.command_output_tail_lines


def test_window_derives_threshold_and_scale():
    s = _s(llm_context_window_tokens=524288)
    assert s.context_scale == 16
    assert s.effective_compress_char_threshold == int(524288 * 3 * 0.6)
    assert s.effective_command_tail_lines == s.command_output_tail_lines * 16


def test_explicit_threshold_wins():
    s = _s(llm_context_window_tokens=524288, context_compress_char_threshold=5000)
    assert s.effective_compress_char_threshold == 5000


def test_read_file_max_lines(tmp_path):
    (tmp_path / "a.txt").write_text("\n".join(str(i) for i in range(2000)))
    small = read_file(tmp_path, "a.txt", 1, 2000)
    assert "capped at 500" in small
    big = read_file(tmp_path, "a.txt", 1, 2000, max_lines=8000)
    assert "capped" not in big and "lines 1-2000 of 2000" in big
