import bz2
import gzip
import io
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests

from scidd.core import SciDD, SciDDCacheManager
from scidd.core.exc import FileResourceCouldNotBeFound

DATA = b"SIMPLE  =                    T"
FORBIDDEN = b"403"
CUT = object() # marks a body whose transfer ends early: (CUT, body)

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
			status, cut = 200, False
			if isinstance(body, tuple):
				body, cut = body[1], True
			if body is None:
				status, body = 404, b""
			elif body == FORBIDDEN:
				status, body = 403, b""
			self.send_response(status)
			self.send_header("Content-Length", str(len(body)))
			self.end_headers()
			self.wfile.write(body[:len(body) // 2] if cut else body) # HTTP/1.0: the connection then closes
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

def file_resource(url, tmp_path, decompress=False, identifier="scidd:/astro/file/galex/gr6/x.fits"):
	s = SciDD(identifier)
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

def test_download_to_a_given_directory(archive, tmp_path, monkeypatch):
	base, files = archive
	files["/x.fits"] = DATA
	s = file_resource(base + "/x.fits.gz", tmp_path / "cache")
	s.filepath # a cached copy must not stand in for the download

	assert s.downloadTo(path=tmp_path / "elsewhere") == tmp_path / "elsewhere" / "x.fits"
	# another process makes the folder between the look for it and the making of it
	monkeypatch.setattr("os.path.lexists", lambda path: False)
	assert s.downloadTo(path=tmp_path / "elsewhere").read_bytes() == DATA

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
	# the cached copy is another file than the uncompressed one asked for:
	# downloadTo must fetch, not trust the name
	base, files = archive
	files["/x.fits.gz"] = b"first"
	s = file_resource(base + "/x.fits.gz", tmp_path)
	s.filepath
	files["/x.fits.gz"] = b"second"

	assert not s.isInCache()
	assert s.downloadTo().read_bytes() == b"second"

@pytest.mark.parametrize("name, body, decompress", [
	("/x.fits", DATA, False),
	("/x.fits.gz", gzip.compress(DATA), False),
	("/x.fits.gz", gzip.compress(DATA), True),
], ids=["plain", "kept-compressed", "decompressed"])
def test_a_cut_download_is_not_kept(archive, tmp_path, name, body, decompress):
	base, files = archive
	files[name] = (CUT, body)
	s = file_resource(base + name, tmp_path, decompress)

	for _ in range(2): # the second call must not find what the first one left
		with pytest.raises(requests.exceptions.ChunkedEncodingError):
			s.filepath
	assert [p for p in tmp_path.rglob("*") if p.is_file()] == []

	files[name] = body
	assert s.filepath.read_bytes() == (DATA if decompress else body)

def test_an_empty_cached_file_is_fetched_again(archive, tmp_path):
	base, files = archive
	files["/x.fits"] = DATA
	s = file_resource(base + "/x.fits", tmp_path)
	folder = tmp_path / s.pathWithinCache()
	folder.mkdir(parents=True)
	(folder / "x.fits").touch()
	(folder / "x.fits.gz").touch()

	assert s.filepath.read_bytes() == DATA

@pytest.mark.parametrize("first, second", [
	(";uniqueid=19980420.n.55", ";uniqueid=20000116.n.55"),
	(";uniqueid=19980420.n.55#1", ""),
	# odd forms from which the resolver reads a "uniqueid" all the same
	(";a=b?uniqueid=19980420.n.55", ";a=b?uniqueid=20000116.n.55"),
	(";uniqueid=19980420.n.55", "#a;b"), # a ";" in the fragment is no parameter
	(";uniqueid=19980420.n.55", ";a=b"), # parameters that name no "uniqueid"
], ids=["two-scans", "no-uniqueid", "after-a-query", "semicolon-in-fragment", "other-parameter"])
def test_2mass_files_of_one_name_are_kept_apart(archive, tmp_path, first, second):
	base, files = archive
	files.update({"/a/hi0550138.fits": b"first image", "/b/hi0550138.fits": b"second image"})
	# where earlier versions put every 2MASS file of this name: it may be either image
	shared = tmp_path / "astro" / "2mass" / "allsky" / "hi0550138.fits"
	shared.parent.mkdir(parents=True)
	shared.write_bytes(b"old file of an unknown image")
	name = "scidd:/astro/file/2mass/allsky/hi0550138.fits"

	a = file_resource(base + "/a/hi0550138.fits", tmp_path, identifier=name + first)
	b = file_resource(base + "/b/hi0550138.fits", tmp_path, identifier=name + second)

	assert (a.filepath.read_bytes(), b.filepath.read_bytes()) == (b"first image", b"second image")
	assert shared.read_bytes() == b"old file of an unknown image"

@pytest.mark.parametrize("unique_id", ["", "..", "../19980420.n.55"])
def test_a_uniqueid_that_is_not_a_folder_name_is_refused(tmp_path, unique_id):
	s = file_resource("http://127.0.0.1:9/x", tmp_path, identifier=f"scidd:/astro/file/2mass/allsky/x.fits;uniqueid={unique_id}")

	with pytest.raises(ValueError):
		s.filepath

def test_an_unreadable_date_does_not_discard_the_download(archive, tmp_path, monkeypatch):
	base, files = archive
	files["/x.fits"] = DATA
	def unreadable(filepath, response):
		raise ValueError("unreadable date")
	monkeypatch.setattr("scidd.core.scidd.set_file_time_to_last_modified", unreadable)
	s = file_resource(base + "/x.fits", tmp_path)

	with pytest.raises(ValueError, match="unreadable date"):
		s.filepath
	assert s.filepath.read_bytes() == DATA
