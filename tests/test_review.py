import subprocess
from dataclasses import replace

import pytest

from bridge_v2 import review


def git(root, *args):
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Demo",
            "-c",
            "user.email=test@example.org",
            "-c",
            "core.hooksPath=/dev/null",
            *args,
        ],
        cwd=root,
        capture_output=True,
        check=True,
    )


@pytest.fixture
def repo(rig):
    parent = rig.s.root / "work"
    root = parent / "app"
    root.mkdir(parents=True)
    git(parent, "init", "-q")
    (parent / "outside").write_text("old\n")
    (root / "名 字.py").write_text("old\n")
    (root / "gone").write_text("deleted\n")
    git(parent, "add", ".")
    git(parent, "commit", "-qm", "base")
    (parent / "outside").write_text("PRIVATE_OUTSIDE\n")
    (root / "名 字.py").write_text("stage\n")
    (root / "blob").write_bytes(b"a\x00b")
    (root / ":(glob)*").write_text("literal\n")
    git(root, "add", ".")
    (root / "名 字.py").write_text("later\n")
    (root / "gone").unlink()
    (root / "private.env").write_text("PRIVATE_NEW\n")
    rig.s.b = replace(rig.s.b, diff_root=str(root), diff_id=review.identity(root))
    rig.s.grants[1] = rig.s.b
    rig.bind("B")
    return root


def test_git_review_scoped_read_only_with_staged_and_unstaged(rig, repo):
    index = repo.parent / ".git/index"
    original = index.read_bytes()
    rig.p.click(rig.p.button("diff"))
    items = rig.b.view.review
    assert items.untracked == 1
    assert all(not c.patch for c in items.changes)
    assert len(items.changes) == 5
    assert len({c.path for c in items.changes}) == 4
    assert "private.env" not in str(rig.p.cards) and "outside" not in str(rig.p.cards)
    assert not rig.p.posts()
    rig.p.choose("暂存 · +1 −1 · 名 字")
    assert "-old\n+stage" in rig.p.posts()[-1]
    rig.p.choose("工作区 · +1 −1 · 名 字")
    assert "-stage\n+later" in rig.p.posts()[-1]
    rig.p.choose("gone")
    assert "-deleted" in rig.p.posts()[-1]
    rig.p.choose(":(glob)*")
    assert "+literal" in rig.p.posts()[-1]
    rig.p.choose("blob")
    assert len(rig.p.posts()) == 4 and "二进制" in str(rig.p.sent[-1])
    assert "PRIVATE" not in str(rig.p.sent)
    assert index.read_bytes() == original and not rig.s.agent.mock_calls


def test_changed_diff_requires_refresh_and_tokens_are_scoped(rig, repo):
    rig.p.text("/diff")
    mid, picker = rig.p.picker()
    old = (mid, picker["value"])
    for kwargs in [{"owner": "other"}, {"chat": "other"}]:
        rig.p.click(old, option="1", **kwargs)
    rig.p.click(("wrong", old[1]), option="1")
    rig.p.click(old, option="99")
    (repo / "名 字.py").write_text("other\n")
    rig.p.choose("工作区 · +1 −1 · 名 字")
    assert not rig.p.posts() and "已变动" in str(rig.p.sent[-1])
    rig.p.click(rig.p.button("diff_refresh"))
    rig.p.click(old, option="1")
    assert not rig.p.posts()
    rig.p.choose("工作区 · +1 −1 · 名 字")
    assert "+other" in rig.p.posts()[-1]
    rig.b.view.review.expires = 0
    rig.b.tick()
    rig.p.choose("gone")
    assert len(rig.p.posts()) == 1
    rig.p.click(rig.p.button("diff_refresh"))
    rig.s.grants.clear()
    rig.p.choose("gone")
    assert len(rig.p.posts()) == 1


def test_review_paging_and_lazy_segments(rig, repo):
    for i in range(12):
        (repo / f"added{i:02}").write_text("line\n" * 2200)
    git(repo, "add", "added*")
    rig.p.text("/diff")
    assert rig.p.button("diff_next")
    rig.p.click(rig.p.button("diff_next"))
    rig.p.choose("added10")
    assert len(rig.p.posts()) == 1 and rig.p.button("diff_more")
    assert "(1/3)" in str(rig.p.picker())
    rig.p.click(rig.p.button("diff_prev"))
    rig.p.click(rig.p.button("diff_next"))
    rig.p.choose("added10")
    assert len(rig.p.posts()) == 2
    rig.p.click(rig.p.button("diff_more"))
    assert len(rig.p.posts()) == 3 and not rig.p.button("diff_more")
    assert sum(p.count("+line") for p in rig.p.posts()) == 2200
    assert all(p.count("```") == 2 and len(p.encode()) <= 6500 for p in rig.p.posts())
    rig.p.click(rig.p.button("diff_prev"))
    assert not rig.p.button("diff_more")


def test_no_implicit_repo_and_demo_with_no_git(rig, monkeypatch):
    rig.bind()
    monkeypatch.setattr(
        review, "_git", lambda *_: pytest.fail("Git unexpectedly invoked")
    )
    rig.p.text("/diff")
    assert not rig.p.picker() and not rig.b.view.draft
    rig.p.text("/变更演示")
    rig.p.choose("README.md")
    assert "默认主题跟随系统" in rig.p.posts()[0]
    rig.bind("B")
    rig.p.choose("README.md")
    assert len(rig.p.posts()) == 1


def test_identity_and_output_bound(rig, repo, monkeypatch):
    rig.p.text("/diff")
    repo.rename(repo.with_name("moved"))
    repo.mkdir()
    rig.p.choose("gone")
    assert not rig.p.posts()
    monkeypatch.setattr(review, "MAX_OUTPUT", 2)
    with pytest.raises(review.ReviewError):
        review.identity(repo)


def test_demo_out_of_order_progress_and_compact_titles(rig):
    rig.bind()
    rig.p.text("/变更演示")
    mid, _ = rig.p.picker()
    summary, rows = [
        row["text"]["content"]
        for row in rig.p.cards[mid]["elements"]
        if row["tag"] == "div"
    ]
    assert summary == "3 个文件 · 4 项变更 · +5 −3"
    assert rows.count("app/theme.py") == 1
    assert "已展开 0/4 项" in str(rig.p.cards[mid])
    for count, (label, title) in enumerate(
        [
            ("工作区 · +1 −1 · app/theme.py", "2. theme.py · 工作区"),
            ("暂存 · +1 −1 · app/theme.py", "1. theme.py · 暂存"),
            ("README.md", "4. README.md · 工作区"),
            ("tests/test_theme.py", "3. test_theme.py · 工作区"),
        ],
        1,
    ):
        rig.p.choose(label)
        assert rig.p.sent[-1][2]["zh_cn"]["title"] == title
        assert f"已展开 {count}/4 项" in str(rig.p.cards[mid])
    assert not rig.p.button("diff_open")
    rig.p.choose("README.md")
    assert "已展开 4/4 项" in str(rig.p.cards[mid])
    assert str(rig.p.picker()).count("✓") == 4


def test_next_item_skips_opened_and_rejects_stale_action(rig):
    rig.bind()
    rig.p.text("/变更演示")
    rig.p.choose("暂存")
    rig.p.choose("README.md")
    action = rig.p.button("diff_open", "第 2 项")
    rig.p.click(action)
    rig.p.click(action)
    assert len(rig.p.posts()) == 3
    assert "+THEME = 'system'" in rig.p.posts()[-1]
    rig.p.click(rig.p.button("diff_open", "第 3 项"))
    assert not rig.p.button("diff_open")


def test_refresh_preserves_only_unchanged_layers(rig, repo):
    rig.p.text("/diff")
    mid, _ = rig.p.picker()
    rig.p.choose("暂存 · +1 −1 · 名 字")
    rig.p.choose("工作区 · +1 −1 · 名 字")
    assert "已展开 2/4 项" in str(rig.p.cards[mid])
    (repo / "名 字.py").write_text("other\n")
    (repo / ":(glob)*").unlink()
    git(repo, "rm", "--cached", "--", ":(literal):(glob)*")
    rig.p.click(rig.p.button("diff_refresh"))
    assert "已展开 1/3 项" in str(rig.p.cards[mid])
    assert [c.layer for c in rig.b.view.review.progress] == ["暂存"]
    rig.p.choose("工作区 · +1 −1 · 名 字")
    assert "+other" in rig.p.posts()[-1]
    assert rig.p.button("diff_open", "gone")
    rig.b.view.review.expires = 0
    rig.b.tick()
    assert not rig.b.view.review.progress
    rig.p.click(rig.p.button("diff_refresh"))
    assert "已展开 0/3 项" in str(rig.p.cards[mid])


def test_two_layers_stay_together_at_page_boundary(rig, monkeypatch):
    changes = [review.Change(str(n), True, 1, 0, "+one\n") for n in range(7)]
    changes.extend(review.example().changes[:2])
    index = review.Review(changes, 0, demo=True)
    assert index.pages == [range(7), range(7, 9)]
    monkeypatch.setattr(review, "example", lambda: index)
    rig.bind()
    rig.p.text("/变更演示")
    mid, picker = rig.p.picker()
    rig.p.click((mid, picker["value"]), option="8")
    assert not rig.p.posts()
    rig.p.click(rig.p.button("diff_next"))
    rig.p.choose("暂存")
    assert "+THEME = 'dark'" in rig.p.posts()[-1]
    rig.p.click(rig.p.button("diff_open", "第 9 项"))
    assert "+THEME = 'system'" in rig.p.posts()[-1]
    assert not rig.p.button("diff_open")


def test_progress_tracks_successful_posts_and_retries_only_card(rig, monkeypatch):
    rig.bind()
    rig.p.text("/变更演示")
    mid, picker = rig.p.picker()

    def fail(*args):
        raise TimeoutError()

    with monkeypatch.context() as m:
        m.setattr(rig.b.transport, "create", fail)
        with pytest.raises(TimeoutError):
            rig.p.choose("README.md")
    assert not rig.b.view.review.progress
    with monkeypatch.context() as m:
        m.setattr(rig.b.transport, "patch", fail)
        with pytest.raises(TimeoutError):
            rig.p.choose("README.md")
    assert rig.b.view.review.dirty
    rig.p.click((mid, picker["value"]), option="4")
    rig.b.tick()
    assert len(rig.p.posts()) == 1
    assert not rig.b.view.review.dirty
    assert "已展开 1/4 项" in str(rig.p.cards[mid])
