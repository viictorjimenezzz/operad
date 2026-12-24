import pytest
from pydantic import ValidationError

from operad.core.llm import ImagePart

OK = ["data:image/png;base64,iVBORw0KGgo=", "https://example.com/a.png", "https://cdn.example.com/a.png", "https://8.8.8.8/a.png"]
BAD = ["http://example.com/a.png", "file:///etc/passwd", "ftp://x/y", "https://localhost/a.png", "https://127.0.0.1/a.png",
       "https://169.254.169.254/latest", "https://[::1]/a.png", "https://[::ffff:10.0.0.1]/a", "https://10.1.2.3/x",
       "https://192.168.0.1/x", "https://u:p@example.com/a.png", "https://metadata/x", "https://a.localhost/x",
       "https://127.1/x", "https://0177.0.0.1/x", "https://0x7f.0.0.1/x", "https://169.254.43518/latest",  # IPv4 short forms
       "https://[64:ff9b::127.0.0.1]/x", "https://metadata.google.internal/x", "https://printer.local/x",
       "https://[::ffff:0:127.0.0.1]/x", "data:text/html;base64,PGgxPg=="]  # NAT64, SIIT, internal names, non-image data:


@pytest.mark.parametrize("url", OK)
def test_url_allowed(url):
    assert ImagePart(url=url).url == url


@pytest.mark.parametrize("url", BAD)
def test_url_rejected(url):
    with pytest.raises(ValidationError):
        ImagePart(url=url)


def test_media_type_is_an_image_type():
    assert ImagePart(data_base64="iVBORw0KGgo=", media_type="image/svg+xml").media_type == "image/svg+xml"
    for bad in ("text/html", "image/", "application/json", "image/png\nX-Evil: 1"):
        with pytest.raises(ValidationError):
            ImagePart(data_base64="iVBORw0KGgo=", media_type=bad)
