from trame_llm.render import markdown_to_html


def test_markdown_structure():
    html = markdown_to_html(
        "### Classes\n\n- **vtkPolyData**\n- **vtkRenderer**\n\nUse `vtkNew`."
    )
    assert "<h3>Classes</h3>" in html
    assert html.count("<li>") == 2
    assert "<strong>vtkPolyData</strong>" in html
    assert "<code>vtkNew</code>" in html


def test_fenced_code_and_tables():
    html = markdown_to_html(
        "```python\nprint(1)\n```\n\n| a | b |\n| - | - |\n| 1 | 2 |"
    )
    assert "<pre>" in html
    assert "print(1)" in html
    assert "<table>" in html
    assert "<td>2</td>" in html


def test_unsafe_markup_is_removed():
    html = markdown_to_html(
        "<img src=x onerror=alert(1)> <script>alert(2)</script> [x](javascript:alert(3))"
    )
    assert "onerror" not in html
    assert "<script" not in html
    assert "javascript:" not in html
