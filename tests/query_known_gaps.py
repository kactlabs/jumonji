"""Known J03 gaps: corpus queries whose Jumonji result differs from mongod.

Keys are query indexes in ``tests/query_corpus.py``. Each value says why the result
differs. ``tests/test_query_corpus.py`` fails if a mismatch is missing from this list or
if a listed query starts matching mongod.
"""

KNOWN_GAPS: dict[int, str] = {}
