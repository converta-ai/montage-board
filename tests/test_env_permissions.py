import os
import stat

import pytest

from app.keys import set_env_value


@pytest.mark.skipif(os.name != "posix", reason="Requires POSIX file modes")
@pytest.mark.parametrize("initial_mode", [None, 0o600, 0o640])
def test_env_write_preserves_permissions(tmp_path, initial_mode):
    env = tmp_path / ".env"
    if initial_mode is not None:
        env.write_text("OTHER=value\nKEY=old\n", encoding="utf-8")
        env.chmod(initial_mode)

    set_env_value(env, "KEY", "new")

    assert stat.S_IMODE(env.stat().st_mode) == (0o600 if initial_mode is None else initial_mode)
    expected = "KEY=new\n" if initial_mode is None else "OTHER=value\nKEY=new\n"
    assert env.read_text(encoding="utf-8") == expected
