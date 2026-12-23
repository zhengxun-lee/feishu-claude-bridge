from bridge_v2.reader import chunks, outline


def test_directory_splits_large_code_chapter_at_subheadings():
    code = "```python\n# not a heading\n" + "print(123)\n" * 255 + "```\n"
    body = (
        "# Test\n\n## 1. Intro\n\nHello\n\n## 2. Code\n\n"
        + "### 2.1 Foo\n\n"
        + code
        + "\n### 2.2 Bar\n\n"
        + code
        + "\n## 3. End\n\n**总结**：done\n"
    )
    guide = outline(body)
    assert guide.title == "Test"
    assert guide.preamble == "# Test\n\n"
    assert guide.sections[0][1].startswith("## 1. Intro")
    assert guide.preview == "总结：done"
    assert [name for name, _ in guide.sections] == [
        "1. Intro",
        "2.1 Foo",
        "2.2 Bar",
        "3. End",
    ]
    assert guide.full_text == body
    assert all(s.count(code) == 1 for _, s in guide.sections[1:3])


def test_large_outline_groups_without_omitting_chapters():
    body = "".join(f"## Topic {i}\n\n{'原文' * 55}\n\n" for i in range(26))
    guide = outline(body)
    assert 2 <= len(guide.sections) <= 12
    assert guide.full_text == body


def test_fitting_code_and_formula_move_whole():
    text = "引言" * 20 + "\n\n"
    for block in [
        "```python\n# 保持原样\nprint('ok')\n```",
        "$$\nA = B\n\n## Not a title\n$$",
    ]:
        section = "### 5.3 Model\n\n" + block
        assert list(chunks(text + section, 150)) == [text, section]


def test_vertical_table_leaves_literal_blocks_and_narrow_tables_alone():
    table = "| 结构 | 例子 | 作用 |\n|---|---|---|\n| Decoder | A\\|B | $O(n)$ |\n"
    code = "```md\n" + table + "```\n"
    small = "| A | B |\n|---|---|\n| 1 | 2 |\n"
    body = table + "\n" + code + "\n" + small
    [piece] = chunks(body)
    assert "**结构** · Decoder" in piece
    assert "**例子**  A|B" in piece
    assert "**作用**  $O(n)$" in piece
    assert code in piece and small in piece
    assert list(chunks(body, mobile=False)) == [body]


def test_multibyte_oversized_code():
    body = "```python\n" + "print('测试')\n" * 100 + "```"
    parts = list(chunks(body, 128))
    assert all(len(p.encode()) <= 128 and p.count("```") == 2 for p in parts)
    assert sum(p.count("print('测试')") for p in parts) == 100
    raw = "编程" * 999
    assert "".join(chunks(raw, 128)) == raw


def test_no_false_directory_and_mention_hidden():
    assert not outline("## Foo\n\n## Bar\n")
    assert not outline("```\n" + "# example\n" * 200 + "```")
    assert list(chunks('<at user_id="all">all</at>')) == ["[提及已隐藏]"]


def test_fenced_multibyte_text_uses_remaining_space_only_on_first_part():
    source = "测试变量 = 123\n" * 5000
    heading = "## 例子\n\n"
    parts = list(chunks(heading + "```python\n" + source + "```", 192))
    assert parts[0].startswith(heading + "```python\n")
    assert all(len(part.encode()) <= 192 and part.endswith("```") for part in parts)
    assert "".join(part.split("```python\n")[1][:-3] for part in parts) == source
