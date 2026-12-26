# `_id` O(1) Lookup (Indexing Step 1)

**Status:** Completed on branch `varun-improvements`
**Commits:** `0b0f28f`, `5d98fb0`, `b2be80d`, `a1d488b`
**Tests:** `tests/test_id_index.py` (37 tests)
**Full suite:** 477 passed, 2 failed (pre-existing `let=` failures), 101 skipped (need live `mongod`)

---

## Why this was done

The database already stored every document in a hash table:

- `CollectionData.docs` in `jumonji/_store.py` is a Python `dict` keyed by
  `hashable(doc["_id"])`.
- Looking up one key in that `dict` is O(1) — roughly the same cost whether the
  collection has 10 documents or 1,000,000.

But no query used it. Every read and write went through `data.iter_docs()`,
which calls `SnapshotManager.view_all()` and builds a list of **every**
document in the collection before checking the filter. So
`find_one({"_id": 42})` read and checked all N documents. For large in-memory
collections that made the most common lookup in MongoDB — find by `_id` — O(N)
instead of O(1).

The goal of Step 1 was therefore not to invent a new index, but to **connect
the query path to the hash table that already exists**.

| Operation | Before | After |
|---|---|---|
| `find_one({"_id": 42})` | O(N) scan + full snapshot list | O(1) dictionary lookup |
| `find_one({"_id": 42, "v": 1})` | O(N) scan | O(1) lookup, then predicate on the one candidate |
| `find_one({"_id": 999})` (missing) | O(N) scan | O(1) lookup returning no match |
| `update_one({"_id": 42}, ...)` | O(N) scan | O(1) lookup |
| `delete_one({"_id": 42})` | O(N) scan | O(1) lookup |
| `find_one_and_update/delete/replace({"_id": 42}, ...)` | O(N) scan | O(1) lookup |
| `count_documents({"_id": 42})` | O(N) scan | O(1) lookup |
| `find({"name": "foo"})` | O(N) scan | unchanged, O(N) scan |
| `find({"a": {"$gt": 1}})` or `.sort("a")` | O(N) scan | unchanged, O(N) scan |
| `distinct(...)` | O(N) scan | unchanged, O(N) scan |

---

## What was done

### 1. `id_lookup_key(spec)` — `jumonji/_query.py`

A small helper that reads an encoded query filter and returns the
`CollectionData.docs` key if the filter contains a literal top-level `"_id"`.
Otherwise it returns `None`, which means "use the normal full scan".

```python
def id_lookup_key(spec: Mapping[str, Any]) -> Hashable | None:
    if "_id" not in spec:
        return None
    value = spec["_id"]
    if isinstance(value, re.Pattern) or _is_operator_document(value):
        return None
    return hashable(value)
```

Why each part matters:

- **`hashable(value)`** makes BSON-equal values share a key, matching
  MongoDB's equality: `1`, `1.0` and `Decimal128("1")` all map to the same
  key; `NaN` equals `NaN`; subdocuments keep field order and value types.
  This is the same function `CollectionData.insert` uses to key `docs`.
- **`re.Pattern` guard** falls back for regex queries like
  `{"_id": re.compile("^a")}`, which need the regex matcher, not a literal
  key lookup.
- **`_is_operator_document` guard** falls back for operator objects such as
  `{"_id": {"$gt": 1}}` or `{"_id": {"$bogus": 1}}`, so existing error
  behavior (e.g. `unknown operator`) is preserved.
- **`{"_id": None}`** returns the real key `(2,)`, not `None`, so `None` as
  an `_id` is still a fast lookup.
- `{"_id.x": 1}`, `{"$and": [{"_id": 1}, ...]}`, and filters without `_id`
  return `None` and scan as before.

### 2. Read fast path — `jumonji/cursor.py`

`Cursor.__compiled_predicate()` now returns `(predicate, encoded_filter)`.
`Cursor.__matching_documents()` takes the collection read lock, then:

- if `id_lookup_key(encoded_filter)` is not `None`: fetch `data.docs.get(key)`
  and run the full predicate on that one document, returning `[doc]` on a hit
  and `[]` on a miss — **no scan on misses either**;
- otherwise: scan `data.iter_docs()` as before.

The full predicate is always evaluated on the candidate, so extra clauses
like `{"_id": 1, "v": 999}`, projections, `skip`/`limit`, and `sort` keep
their existing behavior. Because `find`, `find_one`, `count_documents`,
cursor indexing, and `to_list` all pass through this path, they all benefit.

### 3. Write fast paths — `jumonji/_writes.py`

Added `_candidates(data, spec)`:

```python
def _candidates(data, spec):
    key = id_lookup_key(spec)
    if key is None:
        return data.iter_docs()
    doc = data.docs.get(key)
    return [(key, doc)] if doc is not None else []
```

It is used in:

- `execute_update` (`update_one`, `update_many`, `replace_one`, bulk writes)
- `execute_delete` (`delete_one`, `delete_many`, bulk writes)
- `execute_find_and_modify` (`find_one_and_update`,
  `find_one_and_replace`, `find_one_and_delete`)

All of these still run under the existing collection locks. Upsert seeding
and duplicate-key checks are unchanged: for example
`update_one({"_id": 1, "v": 999}, ..., upsert=True)` when `_id: 1` exists
still raises `DuplicateKeyError` code 11000 because the seed produces a
duplicate `_id`.

### 4. Tests — `tests/test_id_index.py`

37 tests cover:

- Key helper: plain values, numeric equivalents, `Decimal128`, NaN,
  order-sensitive and value-type-sensitive subdocuments, `None` `_id`,
  regex/operator/`$and`/dotted-path fallbacks.
- Read parity: mixed BSON `_id` types; `find_one` shorthand `find_one(1)`;
  result copy isolation; `count_documents`; cursor indexing; projections.
- Extra clauses and bad operator errors (`{"_id": {"$bogus": 1}}` raises
  `OperationFailure` code 2).
- **No-scan proof:** monkeypatching `CollectionData.iter_docs` to raise
  proves `_id` reads/writes never scan, with a control test showing a
  non-`_id` query does trip the patch.
- Upserts: seed `_id` on missing `_id`; duplicate-key error on existing
  `_id` with failing extra clause; all under the no-scan patch.
- Array `_id` guard: insert and upsert reject array `_id` with code 53;
  changing `_id` in update/replace raises code 66.
- Storage consistency: `data.docs` and `data._snapshots` stay equal after
  inserts, updates, replaces, and deletes.

---

## How to verify

```bash
python3 -m pytest tests/test_id_index.py -q
# 37 passed

python3 -m pytest -q
# 477 passed, 2 failed, 101 skipped
```

The 2 failures are pre-existing on `main` and unrelated to this work:

- `tests/test_api.py::TestFind::test_let_variables_in_expr`
- `tests/test_find_and_modify.py::TestFindOneAndUpdate::test_let_variables`

They fail because `_reject_common` in `jumonji/collection.py` always rejects
`let=` even though `let` evaluation is implemented. The 101 skips are
live-`mongod` differential tests; no `mongod` is running here.

---

## Known limits and trade-offs

- **Only literal top-level `_id` is fast.** Every other filter still scans
  all documents. An index created with `create_index("email")` still only
  enforces uniqueness; it does not speed up `find({"email": ...})`.
- **Range queries and sorting are still O(N).** A hash table cannot answer
  `{"age": {"$gt": 30}}` or `.sort("age")`; those need sorted indexes.
- **Error parity difference (accepted):** with a literal `_id` filter, the
  predicate only runs on the one candidate document. Runtime errors that a
  full scan would have raised while evaluating other, non-matching documents
  (for example `$expr` dividing by a field that is zero in another document)
  no longer surface. Errors on the matched document still raise normally.
- **`distinct()` still scans**, and has its own full-scan path in
  `jumonji/collection.py`.
- **`docs` and `_snapshots` are kept in sync by parallel assignments** in
  `CollectionData.insert/replace/delete`, not by one shared container. The
  test pins the invariant today; future edits must update both.
- **Existing unrelated issues remain:** the 2 failing `let=` tests, the
  split between `StoreLock` and `CollectionLockManager` (concurrent
  `rename`/`drop` races), dotted collection-name lock-key collisions, and
  the Cartesian-product key builder in `IndexSpec.keys_for`.
- **Tooling:** `mypy` is not installed in this environment, so strict type
  checking was not run. `ruff check` on touched files reports only
  pre-existing warnings. No independent reviewer subagent was dispatched;
  the branch diff was self-reviewed.

---

## Next things to add

### 1. Fix the current blockers first (small, urgent)

- Restore `let=` support in writes by removing the blanket rejection in
  `collection.py` (fixes both failing tests).
- Fix the `StoreLock` vs collection-lock race and dotted lock-key collision
  so concurrent `rename`/`drop` cannot lose or resurrect data.
- Fix compound-index key generation (`IndexSpec.keys_for`) to reject or
  correctly handle multiple array fields before building general indexes on
  top of it.

### 2. Step 2 — general equality hash indexes (biggest speed win)

- Turn `unique_maps`-style bookkeeping into real index maps for all indexes
  (unique and non-unique): `value key -> set of doc keys`.
- Add a small query planner in the read/write paths: if the filter has an
  equality or `$in` clause on an indexed field, fetch candidate keys from
  the index, deduplicate multikey/array entries, then run the existing
  predicate on just those candidates; otherwise fall back to the scan.
- Keep every index updated atomically inside `CollectionData.insert`,
  `replace`, `delete`, and `add_index`.
- Test with randomized documents and queries asserting index-backed results
  equal full-scan results — a differential test against the engine itself.

### 3. Step 3 — sorted indexes for ranges, sorting, and top-k

- Store sorted key lists (with `bisect`) or a small B-tree so `$gt`/`$lt`/
  `$lte`/`$gte` and `.sort(field).limit(k)` use binary search instead of
  scanning every document.
- Use `heapq` for `sort(...).limit(k)` so only the top k keys are kept.
- Add `explain()` so callers can prove which index or scan a query used.

### 4. Later additions

- Fast `distinct()` path for `_id` and indexed fields; remove redundant
  snapshot copies (`_snapshots` duplicates every document).
- Lazy cursors (decode/apply `limit` only as documents are requested) and
  `batch_size`/`max_time_ms` behavior.
- Aggregation pipelines (spec J17): `$match`, `$group`, `$project`, `$sort`,
  `$limit`, `$unwind`, `$lookup`, reusing the existing `_expr.py` operators.
- Persistence to disk (J09/J10) — currently everything is lost when the
  process exits.
- Sessions and multi-operation transactions (J19/J20).
- Collection validators on write (J23 using the existing `_schema.py`).
- Import/export tooling (`dump`/`load` to a file), TTL/sparse/partial
  indexes, async client, `$text` search, collation.
