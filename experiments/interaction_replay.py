"""Verify actual PermissionRequest handling in a temporary, isolated Claude Code."""

import subprocess

from bridge_v2.local import hook_config, share
from bridge_v2.review import identity

from .feishu_replay import APP, OWNER, connected_phone
from .replay import (
    choose_demo_option,
    fixture,
    fixture_agent,
    local_input,
    ready,
    wait_for,
)


def run():
    with fixture() as (env, project, server):
        opts = {"questions": True, "review_edits": True}
        agent = fixture_agent(
            env,
            project,
            hook_config(replies=True, **opts),
            tools="AskUserQuestion,Read,Edit",
        )
        share(
            agent,
            "互动测试",
            APP,
            OWNER,
            replies=True,
            control=True,
            diff_root=str(project),
            diff_id=identity(project),
            **opts,
        )
        ready(agent, project)
        wait_for(agent.snapshot, lambda s: s.status == "idle" and s.composer() == "")
        with connected_phone(env) as phone:

            def button(op, label=""):
                try:
                    return wait_for(lambda: phone.button(op, label), bool)
                except TimeoutError:
                    print(agent.snapshot(), phone.posts())
                    raise

            def command(text):
                wait_for(
                    agent.snapshot, lambda s: s.status == "idle" and s.composer() == ""
                )
                local_input(agent, text)

            phone.text("/sessions")
            phone.click(button("select"))
            phone.click(button("takeover"))
            button("release")
            command("BRIDGE_ASK")
            phone.click(button("pick", "2"))
            confirm = button("decide")
            assert "Beta" in str(phone.cards[confirm[0]])
            phone.click(confirm)
            phone.click(confirm)
            wait_for(phone.posts, lambda posts: posts == ["BETA_OK"])
            print("OK mobile choice received once by real CLI", flush=True)

            command("BRIDGE_ASK")
            phone.click(button("pick", "2"))
            stale = button("decide")
            choose_demo_option(agent, agent.snapshot())
            wait_for(phone.posts, lambda posts: posts[-1] == "CHOICE_OK")
            print("OK local answer wins during mobile preview", flush=True)

            for allow in (False, True):
                # Separate files keep the CLI's unchanged-read cache out of the test.
                server.edit_path = project / ("allow.txt" if allow else "deny.txt")
                server.edit_path.write_text("FIXTURE_BEFORE\n")
                subprocess.run(
                    ["git", "add", "--", server.edit_path.name],
                    cwd=project,
                    env=env,
                    check=True,
                )
                command("BRIDGE_EDIT")
                pick = button("pick", "允许一次" if allow else "拒绝")
                preview = str(phone.cards[pick[0]])
                assert "FIXTURE_BEFORE" in preview and "FIXTURE_AFTER" in preview
                phone.click(stale)
                phone.click(pick)
                confirm = button("decide")
                assert server.edit_path.read_text() == "FIXTURE_BEFORE\n"
                phone.click(confirm)
                wait_for(
                    phone.posts,
                    lambda posts, count=4 if allow else 3: len(posts) == count,
                )
                expected = "FIXTURE_AFTER\n" if allow else "FIXTURE_BEFORE\n"
                assert server.edit_path.read_text() == expected
                print("OK edit", "approved" if allow else "denied", flush=True)
            phone.click(button("release"))
            button("takeover")
            phone.text("/diff")
            wait_for(phone.picker, bool)
            mid, picker = phone.picker()
            assert len(picker["options"]) == 3 and "2 个文件" in str(phone.cards[mid])
            phone.choose("工作区 · +1 −1 · allow.txt")
            wait_for(phone.posts, lambda p: "-FIXTURE_BEFORE\n+FIXTURE_AFTER" in p[-1])
            wait_for(
                lambda: str(phone.cards[mid]), lambda card: "已展开 1/3 项" in card
            )
            phone.click(button("diff_open"))
            wait_for(
                lambda: str(phone.cards[mid]), lambda card: "已展开 2/3 项" in card
            )
            assert "+FIXTURE_BEFORE" in phone.posts()[-1]
            assert not phone.button("release")
            print(
                "OK desktop handback → read-only review of staged and unstaged changes",
                flush=True,
            )


if __name__ == "__main__":
    run()
