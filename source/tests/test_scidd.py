import pytest

from scidd.core import SciDD

@pytest.mark.parametrize("sci_dd", ["scidd:/a/b.fits", "scidd:/a/b.fits#1"])
def test_set_fragment(sci_dd):
	'''
	Setting a fragment adds it, replacing any fragment already there.
	'''
	s = SciDD(sci_dd)
	s.fragment = "2"
	assert str(s) == "scidd:/a/b.fits#2"
	with pytest.raises(ValueError):
		s.fragment = None # must not write "#None"
	with pytest.raises(ValueError):
		s.fragment = "3#4" # would read back as "3"
