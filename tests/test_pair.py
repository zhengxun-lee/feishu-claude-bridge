import json
from stat import S_IMODE

import pytest
import yaml
from lark_oapi.api.im.v1 import P2ImMessageReceiveV1

from bridge_v2.pair import save, sender

SOURCE = 'feishu:\n  app_id: "cli_demo"\n  app_secret: "placeholder"\nsecurity:\n  allowed_user_ids:\n    - ""  # owner\n'


@pytest.mark.parametrize(
    ("app", "chat", "kind", "code", "expected"),
    [
        ("cli_demo", "p2p", "user", "test-code", "ou_self"),
        ("cli_other", "p2p", "user", "test-code", None),
        ("cli_demo", "group", "user", "test-code", None),
        ("cli_demo", "p2p", "app", "test-code", None),
        ("cli_demo", "p2p", "user", "other", None),
    ],
)
def test_private_code(app, chat, kind, code, expected):
    event = P2ImMessageReceiveV1(
        {
            "header": {"app_id": app},
            "event": {
                "sender": {"sender_type": kind, "sender_id": {"open_id": "ou_self"}},
                "message": {
                    "chat_type": chat,
                    "message_type": "text",
                    "content": json.dumps({"text": code}),
                },
            },
        }
    )
    assert sender(event, "cli_demo", "test-code") == expected


def test_preserves_config(tmp_path):
    p = tmp_path / "config.yaml"
    p.write_text(SOURCE)
    save(p, SOURCE, "cli_demo", "ou_self")
    assert S_IMODE(p.stat().st_mode) == 0o600
    assert "placeholder" in p.read_text() and "# owner" in p.read_text()
    assert yaml.safe_load(p.read_text())["security"]["allowed_user_ids"] == ["ou_self"]
    with pytest.raises(ValueError):
        save(p, p.read_text(), "cli_demo", "ou_other")
    with pytest.raises(ValueError):
        save(p, SOURCE, "cli_demo", "ou_other")
