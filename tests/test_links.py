"""Chat links must resolve to paper IDs without triggering on unrelated text."""

from ..arxiv_client import ARXIV_LINK, extractArxivId


def test_link_ids_keep_versions_and_legacy_archive_names():
    text = (
        "参考 [论文](https://arxiv.org/html/1706.03762v7#S1)，"
        "以及 http://export.arxiv.org/pdf/hep-th/9901001v2.pdf?download=1 "
        "和 arxiv.org/abs/0704.0001。"
    )
    assert ARXIV_LINK.findall(text) == ["1706.03762v7", "hep-th/9901001v2", "0704.0001"]
    assert (
        extractArxivId("https://arxiv.org/pdf/hep-th/9901001v2.pdf")
        == "hep-th/9901001v2"
    )
    assert extractArxivId(" 1706.03762 ") == "1706.03762"


def test_unrelated_text_and_malformed_links_do_not_trigger():
    text = (
        "1706.03762 https://notarxiv.org/abs/1706.03762 "
        "https://example.org/arxiv.org/pdf/1706.03762 "
        "https://arxiv.org/list/cs.AI/recent https://arxiv.org/abs/1706.037621 "
        "https://arxiv.org/pdf/1706.03762.pdf.exe arxiv.org/abs/1706.03762/other"
    )
    assert not ARXIV_LINK.search(text)
