import pytest
import requests

from scidd.core import API
from scidd.core.exc import ErrorInAccessingAPI

def test_server_error_names_the_status(monkeypatch):
	reply = requests.Response()
	reply.status_code, reply._content = 500, b"<html>Internal Server Error</html>"
	monkeypatch.setattr(requests.Session, "get", lambda self, url, params: reply)

	with pytest.raises(ErrorInAccessingAPI, match="(?s)HTTP 500.*Internal Server Error"):
		API().get("/astro/data/filename-search")
