import pytest

from labrador.core.keys import web_key

# The page address in one fixed form: https, lower-case host, no fragment,
# no tracking parameters, one rule for the last slash.
CASES = {
    "http://lab.example/news/post": "https://lab.example/news/post",
    "https://Lab.Example/News/Post": "https://lab.example/News/Post",
    "https://lab.example/a#section": "https://lab.example/a",
    "https://lab.example/a?utm_source=rss&utm_medium=feed": "https://lab.example/a",
    "https://lab.example/a?id=7&utm_campaign=x&fbclid=abc": "https://lab.example/a?id=7",
    "https://lab.example/a/": "https://lab.example/a",
    "https://lab.example/a/?page=2": "https://lab.example/a?page=2",
    "https://lab.example/": "https://lab.example/",
    "https://lab.example": "https://lab.example/",
    "http://lab.example:80/a": "https://lab.example/a",
    "https://lab.example:443/a": "https://lab.example/a",
    "http://lab.example:8080/a": "https://lab.example:8080/a",
    "  https://lab.example/a \n": "https://lab.example/a",
}


@pytest.mark.parametrize("address", CASES)
def test_one_fixed_form(address):
    assert web_key(address) == CASES[address]


# The key an item has when a connector other than web finds the thing at this address.
ITEM_KEYS = {
    "https://arxiv.org/abs/2611.00002": "arxiv:2611.00002",
    "https://arxiv.org/abs/2611.00002v3": "arxiv:2611.00002",
    "https://arxiv.org/pdf/2611.00002": "arxiv:2611.00002",
    "https://arxiv.org/html/2611.00002v1": "arxiv:2611.00002",
    # arXiv gives each paper a DOI of its own.
    "https://doi.org/10.48550/arXiv.2611.00002": "arxiv:2611.00002",
    # A folder or a file of a repository or a model is that repository or model.
    "https://github.com/lab-one/tool/tree/main/src": "gh:repo:lab-one/tool",
    "https://github.com/lab-one/tool/blob/main/README.md": "gh:repo:lab-one/tool",
    "https://huggingface.co/lab-one/model-seven/tree/main": "hf:lab-one/model-seven",
    "https://github.com/lab-one/tool": "gh:repo:lab-one/tool",
    "https://github.com/lab-one/tool/": "gh:repo:lab-one/tool",
    "https://github.com/lab-one/tool/releases/tag/v2.0": "gh:release:lab-one/tool@v2.0",
    "https://huggingface.co/lab-one/model-seven": "hf:lab-one/model-seven",
    "https://x.com/LabOne/status/1234567890": "x:post:1234567890",
    "https://twitter.com/LabOne/status/1234567890": "x:post:1234567890",
    # A DOI reads the same in any case, and OpenAlex gives it in lower case.
    "https://doi.org/10.1234/Lab.One-7": "doi:10.1234/lab.one-7",
    "https://dx.doi.org/10.1234/lab.one-7": "doi:10.1234/lab.one-7",
    "https://openalex.org/W4400000001": "openalex:W4400000001",
    "https://openalex.org/works/W4400000001": "openalex:W4400000001",
    # Any other address is a web page, in its fixed form.
    "https://github.com/lab-one/tool/security/advisories": "https://github.com/lab-one/tool/security/advisories",
    "https://huggingface.co/blog/lab-one/a-post": "https://huggingface.co/blog/lab-one/a-post",
    "http://Lab.Example/news/post/?utm_source=x": "https://lab.example/news/post",
}


@pytest.mark.parametrize("address", ITEM_KEYS)
def test_the_key_of_the_item_at_an_address_whichever_connector_finds_it(address):
    from labrador.core.keys import item_key

    assert item_key(address) == ITEM_KEYS[address]
