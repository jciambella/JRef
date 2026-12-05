"""Add by DOI or arXiv ID: recognising identifiers in pasted text (core, no Qt)."""

from __future__ import annotations

import pytest

from bibmanager.core.extractor import Identifier, parse_identifiers


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("10.1016/j.jmps.2020.104159", ["10.1016/j.jmps.2020.104159"]),
        ("https://doi.org/10.1016/J.JMPS.2020.104159.", ["10.1016/j.jmps.2020.104159"]),  # case, final dot
        ("doi: 10.1007/s00205-019-01418-8 and arXiv:2301.01234v2", ["10.1007/s00205-019-01418-8", "arXiv:2301.01234"]),
        ("2301.01234\nhttps://arxiv.org/abs/hep-th/9901001v1\nmath.AG/0601001",
         ["arXiv:2301.01234", "arXiv:hep-th/9901001", "arXiv:math.AG/0601001"]),
        ("https://arxiv.org/pdf/2405.12345v3.pdf", ["arXiv:2405.12345"]),
        ("https://doi.org/10.48550/arXiv.2301.01234", ["arXiv:2301.01234"]),  # DataCite DOI of arXiv itself
        ("10.1007/hep-th/9901001", ["10.1007/hep-th/9901001"]),  # an old arXiv ID inside a DOI stays a DOI
        ("2301.01234, arXiv:2301.01234v1 and https://arxiv.org/abs/2301.01234", ["arXiv:2301.01234"]),  # once
        ("version 1.2 of 2020.10415", []),  # not a month: not an arXiv ID
        ("Phys. Rev. Lett. 120, 1 (2018)", []),
        ("", []),
    ],
)  # fmt: skip
def test_identifiers_in_pasted_text(text: str, expected: list[str]) -> None:
    assert [str(i) for i in parse_identifiers(text)] == expected


def test_identifier_kinds_keep_the_order_of_the_text() -> None:
    assert parse_identifiers("arXiv:1712.00001 then 10.1103/PhysRevLett.120.010101") == [
        Identifier("arxiv", "1712.00001"),
        Identifier("doi", "10.1103/physrevlett.120.010101"),
    ]
