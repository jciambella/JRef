"""Finding LaTeX formulas in Markdown notes (core/mathtext.py, pure Python)."""

from __future__ import annotations

import pytest

from bibmanager.core.mathtext import Formula, clean_tex, fence_equations, substitute


def _mark(index: int, formula: Formula) -> str:
    return f"<{'D' if formula.display else 'I'}{index}>"


def _sub(text: str) -> tuple[str, list[tuple[str, bool]]]:
    out, formulas = substitute(text, _mark)
    return out, [(f.tex, f.display) for f in formulas]


def test_inline_formulas_with_dollars_and_parentheses() -> None:
    out, found = _sub(r"Stress $\sigma = E\varepsilon$ and strain \(\varepsilon_{ij}\), then $a_i b_j$.")
    assert out == "Stress <I0> and strain <I1>, then <I2>."
    assert found == [(r"\sigma = E\varepsilon", False), (r"\varepsilon_{ij}", False), ("a_i b_j", False)]


@pytest.mark.parametrize(
    "text",
    [
        "It costs $5 and $10.",  # Pandoc's rule: no digit right after the closing dollar
        "price $ 5 $ here",  # no space after the opening or before the closing dollar
        r"An escaped \$x\$ is text.",
        "`code with $x$ inside`",
        "``nested `code` with $y$``",
        "unclosed $$ a = b\n\nnext paragraph $$",  # a formula never crosses a blank line
        "```python\nx = '$a$'\n```",
    ],
)
def test_text_that_is_not_a_formula_stays_as_written(text: str) -> None:
    assert _sub(text) == (text, [])


def test_dollar_amount_before_a_formula_does_not_swallow_it() -> None:
    out, found = _sub("Costs $5 and $x$ is math.")
    assert out == "Costs $5 and <I0> is math."
    assert found == [("x", False)]


def test_displayed_formulas_get_a_paragraph_of_their_own() -> None:
    out, found = _sub("The energy is\n$$\nW = \\frac{\\mu}{2}(I_1 - 3)\n$$\nwhere mu is the shear modulus.")
    assert found == [(r"W = \frac{\mu}{2}(I_1 - 3)", True)]
    assert out.split("\n") == ["The energy is", "", "", "<D0>", "", "", "where mu is the shear modulus."]
    out, found = _sub(r"Inline then \[ c = d \] tail")
    assert out == "Inline then \n\n<D0>\n\ntail" and found == [("c = d", True)]


def test_displayed_formula_stays_inside_its_quote_or_list_item() -> None:
    out, _ = _sub("> Quoted $$x = 1$$ end")
    assert out.split("\n") == ["> Quoted ", ">", "> <D0>", ">", "> end"]
    out, _ = _sub("- item with $$\n  a = b\n  $$\n- next item")
    assert out.split("\n") == ["- item with ", "", "  <D0>", "", "  ", "- next item"]


def test_equation_environments_are_displayed_without_labels_or_numbers() -> None:
    out, found = _sub("\\begin{equation}\n  F = m a \\label{eq:newton}\n\\end{equation}\nafter")
    assert found == [("F = m a", True)]
    _, found = _sub(r"\begin{align*} a &= b \nonumber \\ c &= d \end{align*}")
    assert found == [(r"\begin{aligned} a &= b  \\ c &= d \end{aligned}", True)]


def test_fenced_math_and_latex_blocks_of_formulas_are_typeset() -> None:
    out, found = _sub("```latex\n\\sigma = E\\varepsilon\n\\tau = G\\gamma\n```")
    assert found == [(r"\sigma = E\varepsilon", True), (r"\tau = G\gamma", True)]  # one equation per line
    assert out.split("\n") == ["", "<D0>", "", "<D1>", ""]
    _, found = _sub("```math\na = b\n  + c\n```")  # a continuation line belongs to the equation above
    assert found == [("a = b\n+ c", True)]
    _, found = _sub("> ```tex\n> E = m c^2\n> ```")
    assert found == [("E = m c^2", True)]


@pytest.mark.parametrize(
    "body",
    [
        "\\documentclass{article}\n\\begin{document}x\\end{document}",
        "\\section{Results}\nThe stress $\\sigma$ grows",
        "as shown in \\cite{Anand_2023}",
        "\\begin{itemize}\\item one\\end{itemize}",
    ],
)
def test_latex_source_in_a_fence_stays_code(body: str) -> None:
    assert fence_equations(body) is None
    text = f"```latex\n{body}\n```"
    assert _sub(text) == (text, [])


def test_formula_sources_keep_their_delimiters_for_copying() -> None:
    _, formulas = substitute(r"Inline $x^2$ and $$y = 1$$", _mark)
    assert [f.source for f in formulas] == ["$x^2$", "$$y = 1$$"]
    _, formulas = substitute("```math\nz = 2\n```", _mark)
    assert formulas[0].source == "$$z = 2$$"


def test_clean_tex_prepares_common_constructs_for_the_typesetter() -> None:
    assert clean_tex(r"J = \det \mathbf{F}") == r"J = \det\, \mathbf{F}"
    assert clean_tex(r"\det(\mathbf{F})") == r"\det(\mathbf{F})"
    assert clean_tex(r"\operatorname{tr}\mathbf{C}") == r"\operatorname{tr}\,\mathbf{C}"
    assert clean_tex(r"\bigg( \bm{\sigma} \Big]") == r"( \boldsymbol{\sigma} ]"
    assert clean_tex(r"$$ x \tag{3} $$") == "x"
    assert clean_tex(r"see \eqref{eq:a}") == "see (?)"
    assert clean_tex(r"\begin{gather} a \\ b \end{gather}") == r"\begin{gathered} a \\ b \end{gathered}"
    assert clean_tex(r"\begin{alignat}{2} a &= b \end{alignat}") == r"\begin{aligned} a &= b \end{aligned}"
