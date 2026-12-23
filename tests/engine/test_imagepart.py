import pytest
from pydantic import ValidationError

from operad.core.llm import ImagePart

OK = ["data:image/png;base64,iVBORw0KGgo=", "https://example.com/a.png", "https://8.8.8.8/a.png"]
BAD = ["http://example.com/a.png", "file:///etc/passwd", "ftp://x/y", "https://localhost/a.png", "https://127.0.0.1/a.png",
       "https://169.254.169.254/latest", "https://[::1]/a.png", "https://[::ffff:10.0.0.1]/a", "https://10.1.2.3/x",
       "https://192.168.0.1/x", "https://u:p@example.com/a.png", "https://metadata/x", "https://a.localhost/x"]


@pytest.mark.parametrize("url", OK)
def test_url_allowed(url):
    assert ImagePart(url=url).url == url


@pytest.mark.parametrize("url", BAD)
def test_url_rejected(url):
    with pytest.raises(ValidationError):
        ImagePart(url=url)
