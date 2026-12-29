from hackagent.core.settings import read_config_file
from hackagent.interfaces.cli.utils import load_config_file


def test_config_files_are_read_as_utf8(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_bytes("goal: “quoted” नमस्ते\n".encode("utf-8"))
    expected = {"goal": "“quoted” नमस्ते"}
    assert read_config_file(path) == expected
    assert load_config_file(str(path)) == expected
