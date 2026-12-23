from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from bridge_v2.feishu import Transport, dispatcher
from bridge_v2.local import Grant
from bridge_v2.service import Bridge
from bridge_v2.session import Refused, Snapshot
from experiments.feishu_replay import APP, OWNER, Phone


class Sessions:
    def __init__(self, root):
        self.root = root
        self.a = Grant("a" * 32, 1, "A", APP, OWNER, True, True)
        self.b = Grant("b" * 32, 2, "B", APP, OWNER, False, False)
        self.grants = [self.a, self.b]
        self.phase = "idle"
        self.reason = None
        self.epoch = "1"
        self.agent = Mock()
        self.agent.snapshot.return_value = Snapshot(
            "idle", "──────\n❯ \n──────\nfooter"
        )

    def observe(self, g):
        self.connect(g)
        return Snapshot(self.phase, "DO NOT TRANSMIT", self.reason)

    def connect(self, g):
        if g not in self.grants:
            raise Refused()
        return self.agent

    def load(self, sid):
        return next(g for g in self.grants if g.sid == sid)

    def turn(self, g):
        return self.epoch

    def discover(self):
        return self.grants.copy()


@pytest.fixture
def rig(tmp_path):
    sessions = Sessions(tmp_path)
    phone = Phone()
    service = Bridge(sessions, Transport(phone.api))

    def submit(request):
        service.handle(request)
        return True

    phone.handler = dispatcher(APP, OWNER, submit)

    def bind(label="A", *, mobile=True):
        phone.text("/sessions")
        phone.click(phone.button("select", label))
        assert service.view.grant.label == label
        if mobile and service.view.available:
            phone.click(phone.button("takeover"))
            assert service.view.mobile
            sessions.agent.reset_mock()

    yield SimpleNamespace(s=sessions, p=phone, b=service, bind=bind)
    service.close()
