import bz2
import gzip
import io
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from scidd.core import SciDD, SciDDCacheManager
from scidd.core.exc import FileResourceCouldNotBeFound

DATA = b"SIMPLE  =                    T"
FORBIDDEN = b"403"

def zipped(data):
	buffer = io.BytesIO()
	with zipfile.ZipFile(buffer, "w") as z:
		z.writestr("x.fits", data)
	return buffer.getvalue()

@pytest.fixture
def archive():
	'''A local archive: put bodies in "files"; "/moved/..." redirects to "/...".'''
	files = {}
	class Handler(BaseHTTPRequestHandler):
		def do_GET(self):
			if self.path.startswith("/moved/"):
				self.send_response(301)
				self.send_header("Location", self.path[len("/moved"):])
				self.end_headers()
				return
			body = files.get(self.path)
			status = 200
			if body is None:
				status, body = 404, b""
			elif body == FORBIDDEN:
				status, body = 403, b""
			self.send_response(status)
			self.send_header("Content-Length", str(len(body)))
			self.end_headers()
			self.wfile.write(body)
		do_HEAD = do_GET
		def log_message(self, *args):
			pass
	server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
	thread = threading.Thread(target=server.serve_forever)
	thread.start()
	yield f"http://127.0.0.1:{server.server_port}", files
	server.shutdown()
	thread.join()
	server.server_close()

def file_resource(url, tmp_path, decompress=False):
	s = SciDD("scidd:/astro/file/galex/gr6/x.fits")
	s.cache = SciDDCacheManager(path=tmp_path)
	s.cache.decompressDownloads = decompress
	s._url = url
	return s

@pytest.mark.parametrize("expected_url, served_name, body, decompress, saved_name, saved", [
	("/x.fits.gz", "/x.fits", DATA, False, "x.fits", DATA),
	("/x.fits", "/x.fits.gz", gzip.compress(DATA), False, "x.fits.gz", gzip.compress(DATA)),
	("/x.fits", "/x.fits.gz", gzip.compress(DATA), True, "x.fits", DATA),
	("/x.fits.gz", "/x.fits.gz", gzip.compress(DATA), True, "x.fits", DATA),
	("/x.fits.gz", "/x.fits.bz2", bz2.compress(DATA), True, "x.fits", DATA),
	("/x.fits", "/x.fits.zip", zipped(DATA), True, "x.fits", DATA),
	("/moved/x.fits", "/x.fits.gz", gzip.compress(DATA), False, "x.fits.gz", gzip.compress(DATA)),
	("/x.fits?key=1", "/x.fits.gz?key=1", gzip.compress(DATA), True, "x.fits", DATA),
	("/x.fits?key=1", "/x.fits.gz?key=1", gzip.compress(DATA), False, "x.fits.gz", gzip.compress(DATA)),
	("/dl?file=x.fits.gz", "/dl?file=x.fits.gz", gzip.compress(DATA), True, "x.fits", DATA),
], ids=["remove-gz", "add-gz", "add-gz-decompress", "gz-decompress", "gz-to-bz2", "add-zip-decompress", "redirect", "query-string-decompress", "query-string", "download-service"])
def test_download_tries_other_compressions(archive, tmp_path, expected_url, served_name, body, decompress, saved_name, saved):
	base, files = archive
	files[served_name] = body
	s = file_resource(base + expected_url, tmp_path, decompress)

	path = s.filepath

	assert (path.name, path.read_bytes()) == (saved_name, saved)
	assert file_resource(base + "/gone", tmp_path, decompress).filepath == path # found in the cache

def test_download_to_a_given_directory(archive, tmp_path):
	base, files = archive
	files["/x.fits"] = DATA
	s = file_resource(base + "/x.fits.gz", tmp_path / "cache")
	s.filepath # a cached copy must not stand in for the download

	assert s.downloadTo(path=tmp_path / "elsewhere") == tmp_path / "elsewhere" / "x.fits"

def test_download_of_a_missing_file_names_what_was_tried(archive, tmp_path):
	base, _ = archive

	with pytest.raises(FileResourceCouldNotBeFound, match=r"x\.fits\.gz, .*x\.fits, .*x\.fits\.bz2"):
		file_resource(base + "/x.fits.gz", tmp_path).filepath

@pytest.mark.parametrize("forbidden", [["/x.fits.gz"], ["/x.fits"]], ids=["given-url", "another-name"])
def test_download_passes_a_403(archive, tmp_path, forbidden):
	base, files = archive
	files.update({name: FORBIDDEN for name in forbidden})
	files["/x.fits.bz2"] = bz2.compress(DATA)

	assert file_resource(base + "/x.fits.gz", tmp_path).filepath.name == "x.fits.bz2"

def test_download_reports_a_refusal(archive, tmp_path):
	base, files = archive
	files["/x.fits.gz"] = FORBIDDEN

	with pytest.raises(NotImplementedError, match="403"):
		file_resource(base + "/x.fits.gz", tmp_path).filepath

def test_download_decompresses_though_a_compressed_copy_is_cached(archive, tmp_path):
	base, files = archive
	files["/x.fits.gz"] = gzip.compress(DATA)
	s = file_resource(base + "/x.fits.gz", tmp_path)
	s.filepath
	s.cache.decompressDownloads = True

	for path in (s.downloadTo(), s.downloadTo()): # fetched, then found in the cache
		assert (path.name, path.read_bytes()) == ("x.fits", DATA)
	assert s.filepath == path

def test_download_does_not_take_a_compressed_copy_as_this_file(archive, tmp_path):
	# 2MASS identifiers that differ only in "uniqueid" share a cache path, and a cut
	# download leaves a short file there: downloadTo must fetch, not trust the name
	base, files = archive
	files["/x.fits.gz"] = b"first"
	s = file_resource(base + "/x.fits.gz", tmp_path)
	s.filepath
	files["/x.fits.gz"] = b"second"

	assert not s.isInCache()
	assert s.downloadTo().read_bytes() == b"second"
