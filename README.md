# jumonji

Jumonji is an embedded, serverless document database for Python that is compatible with
MongoDB. You get a PyMongo-style client with no `mongod` process to run.

The spec is `Jumonji-library-spec-1FS32.pdf` (items J01–J32). This README tracks what is
implemented.

## Status

| Item | Status |
| ---- | ------ |
| J01 PyMongo-shaped `JumonjiClient`, `Database`, `Collection`, `Cursor` | Done (in-memory store) |
| J02 Result objects and errors carry MongoDB error codes | Done (verified against mongod 9.0.2) |
| J03 All query operators (excluding geospatial, `$where`, `$text`) | Done (4,000-query corpus: 0 mismatches vs mongod 9.0.2) |
| J04 BSON comparison and sort order | Done (2,500 sorts byte for byte vs mongod 9.0.2) |
| J05–J32 | Not started |

## Quick start

```python
import datetime
import jumonji
from jumonji import JumonjiClient          # or: from jumonji import MongoClient
from jumonji.objectid import ObjectId

client = JumonjiClient()                   # also accepts "localhost", 27017 / "mongodb://..." / "memory://"
posts = client.blog.posts

post_id = posts.insert_one({"author": "Mike", "date": datetime.datetime.now(datetime.timezone.utc)}).inserted_id
posts.find_one({"_id": post_id})
posts.create_index([("author", jumonji.ASCENDING)])
for post in posts.find({"author": "Mike"}).sort("date", jumonji.DESCENDING).limit(10):
    print(post)
```

Porting PyMongo code means changing the import lines only:

| PyMongo | Jumonji |
| ------- | ------- |
| `import pymongo` | `import jumonji as pymongo` |
| `from pymongo import MongoClient` | `from jumonji import MongoClient` |
| `from bson.objectid import ObjectId` | `from jumonji.objectid import ObjectId` |
| `from pymongo.errors import ...` | `from jumonji.errors import ...` |

## J01 supported subset

Method names and parameter lists match PyMongo 4.x exactly. `tests/test_signatures.py`
checks them against the installed `pymongo`.

- **Client**: `JumonjiClient(host, port, document_class, tz_aware, ...)`, attribute and
  item access, `get_database`, `get_default_database`, `list_database_names`,
  `list_databases`, `drop_database`, `close`, and use as a context manager.
- **Database**: `get_collection`, `create_collection`, `list_collection_names`,
  `list_collections`, `drop_collection`.
- **Collection**: `insert_one`, `insert_many`, `find`, `find_one`, `count_documents`,
  `estimated_document_count`, `update_one`, `update_many`, `replace_one`, `delete_one`,
  `delete_many`, `bulk_write`, `distinct`, `create_index`, `create_indexes`, `drop_index`,
  `drop_indexes`, `list_indexes`, `index_information`, `drop`, `rename`, `options`,
  `find_one_and_update`, `find_one_and_replace`, `find_one_and_delete`.
- **Find and modify**: `find_one_and_*` atomically change or remove the first document
  that matches, in `sort` order. They support `projection`, `upsert`, `let`, and for
  updates `array_filters`, positional operators and pipeline updates. They return the
  document before the change by default, or after it with
  `return_document=ReturnDocument.AFTER` (import `ReturnDocument` from `jumonji`). Like
  mongod's `findAndModify` command, errors raise `OperationFailure` or
  `DuplicateKeyError` instead of `WriteError`.
- **Bulk requests**: `InsertOne`, `UpdateOne`, `UpdateMany`, `ReplaceOne`, `DeleteOne`,
  `DeleteMany` (import them from `jumonji`).
- **Cursor**: iteration, `next`, `to_list`, `sort`, `skip`, `limit`, `batch_size`,
  `max_time_ms`, `comment`, `allow_disk_use`, `clone`, `rewind`, `close`, `distinct`,
  `cursor[i]`, `cursor[a:b]`, and `explain()`.
- **`explain()`**: returns a dictionary of query execution diagnostics without consuming
  the cursor. See [Cursor.explain()](#cursorexplain) below.
- **Query operators**: see J03 below.
- **Update operators**: `$set $unset $inc $setOnInsert`, plus upserts.
- **Projections**: inclusion and exclusion, including dotted paths.
- **Indexes**: single-field and compound index metadata, with unique indexes enforced
  (`DuplicateKeyError`, code 11000).

## J02 results and error codes

Write results and errors have the same classes, codes, messages and `details` as PyMongo
talking to a real mongod.

- **Results**: `InsertOneResult`, `InsertManyResult`, `UpdateResult` (`raw_result` such as
  `{'n': 1, 'upserted': 5, 'nModified': 0, 'ok': 1.0, 'updatedExisting': False}`),
  `DeleteResult` and `BulkWriteResult` (`inserted_count`, `matched_count`,
  `modified_count`, `deleted_count`, `upserted_count`, `upserted_ids`, `bulk_api_result`).
- **Single writes** raise `WriteError` or `DuplicateKeyError` with
  `details = {'index': 0, 'code': ..., 'errmsg': ...}`. Duplicate keys add `keyPattern`
  and `keyValue`.
- **`insert_many` and `bulk_write`** raise `BulkWriteError` (code 65). Its `details`
  hold `writeErrors` (each entry has `index`, `code`, `errmsg` and `op`), `nInserted`,
  `nUpserted`, `nMatched`, `nModified`, `nRemoved` and `upserted`. Ordered bulks stop at
  the first error. Unordered bulks run all inserts, then all updates, then all deletes,
  the same way PyMongo groups them.
- **Commands** (`create_index`, `drop_index`, `rename`) raise `OperationFailure` or
  `DuplicateKeyError` with `details = {'ok': 0.0, 'errmsg', 'code', 'codeName'}`.

| Code | Name | Raised when |
| ---- | ---- | ----------- |
| 2 | BadValue | Bad query in a write filter; `$inc` overflows a 64-bit integer |
| 9 | FailedToParse | Unknown update modifier; modifier value is not a document |
| 14 | TypeMismatch | `$inc` with a non-numeric argument or on a non-numeric field |
| 20 | IllegalOperation | `rename` to the same name |
| 26 | NamespaceNotFound | `rename` of a missing collection |
| 28 | PathNotViable | `$set` through a scalar, null or array element |
| 40 | ConflictingUpdateOperators | Two update paths overlap |
| 48 | NamespaceExists | `rename` onto an existing collection without `dropTarget` |
| 52 | DollarPrefixedFieldName | Top-level `$field` in an update path |
| 53 | InvalidIdField | `_id` is an array or a regex |
| 56 | EmptyFieldName | Update path with an empty component, such as `a..b` |
| 66 | ImmutableField | An update or replacement changes `_id` |
| 72 | InvalidOptions | `drop_index("_id_")` |
| 85 | IndexOptionsConflict | Same index keys under a different name |
| 86 | IndexKeySpecsConflict | Same index name with different keys or options |
| 11000 | DuplicateKey | Unique index violation, including when building a unique index |
| 51108 | (location code) | Invalid `$regex` option letter |

Errors found while a document is being modified carry mongod's `Plan executor error
during update :: caused by ::` prefix. Errors in the update document itself are raised
even when no document matches, as on mongod.

## J03 query operators

| Group | Operators |
| ----- | --------- |
| Comparison | `$eq $ne $gt $gte $lt $lte $in $nin` |
| Logical | `$and $or $nor $not` |
| Element | `$exists $type` (aliases, numeric codes, `"number"`, and lists of types) |
| Evaluation | `$expr $jsonSchema $mod $regex $options` (`i m s x u`) |
| Array | `$all $elemMatch $size` (`$all` also accepts a list of `$elemMatch`) |
| Bitwise | `$bitsAllSet $bitsAllClear $bitsAnySet $bitsAnyClear` (number, bit-position list or BinData mask) |
| Other | `$comment $sampleRate` |

The matcher follows mongod's query semantics:

- A dotted path descends into arrays of documents. A field that is missing along the
  way matches `null` and fails `$exists: true`.
- When a path ends at an array, operators see the array itself and each of its
  elements. A numeric component such as `arr.1` indexes the array. If the element there
  is itself an array, it is compared as a whole and its elements are not matched.
- Comparisons only match values of the same BSON type: `{$gt: 5}` never matches a
  string. NaN only equals NaN.
- `{$elemMatch: {...}}` uses the value form when its first key is an operator
  (`{$gte: 1}`), and the document form otherwise. The document form also matches nested
  arrays, which BSON treats as documents keyed `"0"`, `"1"`, and so on.
- `{field: re.compile(...)}` and `$in` regexes match strings, and also stored regexes
  with the same pattern and flags. PyMongo stores Python patterns with the `u` flag, so a
  `{$regex: "x"}` string (no `u`) does not equal a stored `re.compile("x")`.
- Query errors are raised when the cursor is first iterated, as in PyMongo, with
  mongod's codes (`BadValue` 2, `FailedToParse` 9, and others).

`$expr` evaluates aggregation expressions. In this mode field paths map over arrays,
missing is different from null, and comparisons use the full BSON order. The supported
expressions are field paths, `$$ROOT`, `$$CURRENT`, `$$REMOVE` and `let` variables
(`find(..., let=...)`, plus update, delete and bulk writes), and these operators:
`$literal $eq $ne $gt $gte $lt $lte $cmp $and $or $not $add $subtract $multiply $divide
$mod $abs $ceil $floor $trunc $cond $ifNull $in $size $isArray $arrayElemAt $max $min
$sum $avg $concat $toLower $toUpper $strLenCP $type`. Other aggregation expression
operators raise `UnsupportedFeature` with `spec_id="J18"`.

`$jsonSchema` supports the same draft-4 subset as mongod: `bsonType`, `type`,
`required`, `properties`, `patternProperties`, `additionalProperties`, `minProperties`,
`maxProperties`, `dependencies`, `items`, `additionalItems`, `minItems`, `maxItems`,
`uniqueItems`, `minimum`, `maximum`, `exclusiveMinimum`, `exclusiveMaximum`,
`multipleOf`, `minLength`, `maxLength`, `pattern`, `enum`, `allOf`, `anyOf`, `oneOf`,
`not`, `title` and `description`. Other keywords such as `format` or `$ref` fail with
code 9, as on mongod.

Not supported: `$text` (spec item J24), plus `$where` and the geospatial operators,
which are out of scope for v1. They raise `UnsupportedFeature`. Projection operators
(`$slice`, `$elemMatch`, `$`) and collation are not part of J03.

## J04 comparison and sort order

New BSON value types, importable from `jumonji` with the same API as the `bson`
package: `Int64`, `Decimal128` (same BID bytes as `bson.Decimal128`), `MinKey`, `MaxKey`
and `Timestamp`.

- **Order:** MinKey < empty array < null = missing < numbers < strings < objects < arrays
  < binary < ObjectId < bool < date < timestamp < regex < MaxKey.
- **Numbers:** compare by exact value across int, Int64, double and Decimal128, so
  `Decimal128("0.1")` is less than the double `0.1`. NaN equals NaN and sorts lowest.
- **`$inc` and `$expr` arithmetic:** int32 overflow becomes Int64. A double makes the
  result a double, and a Decimal128 makes it a Decimal128.
- **Sort keys:** built like mongod's index keys. Ascending sorts use the smallest
  element of an array, descending the largest. Fields that share an array build compound
  keys per element.
- **Errors:** sorting on two different arrays raises code 2 ("parallel arrays"), and an
  ambiguous numeric path raises 16746. `{"$natural": ±1}` is supported.
- **Ties:** mongod's tie order is unspecified. Jumonji keeps insertion order, so add
  `_id` to a sort if you need a fixed order.
- **Empty timestamps:** a top-level `Timestamp(0, 0)` is replaced with the current time
  on insert, as mongod does.

`tests/test_sort_corpus.py` is the J04 acceptance test. It runs 2,500 seeded sorts, with
filters, limits and skips, over every type. Each result must equal mongod's byte for byte
(a SHA-256 over the BSON of every returned document). mongod's answers are recorded in
`tests/fixtures/sort_corpus_mongod.json`. Re-record them with
`python tests/sort_corpus.py --record mongodb://localhost:27017`.

## Cursor.explain()

`Cursor.explain()` returns a dictionary of query execution diagnostics. It runs the same
collection scan the cursor would perform on iteration, without consuming the cursor — the
cursor can still be iterated normally afterwards.

```python
client = JumonjiClient()
people = client.mydb.people
people.insert_many([
    {"name": "alice", "age": 30, "city": "London"},
    {"name": "bob",   "age": 25, "city": "Paris"},
    {"name": "carol", "age": 35, "city": "London"},
])

cursor = people.find({"city": "London"}).skip(0).limit(10)
result = cursor.explain()

# queryPlanner shows what Jumonji decided to do
print(result["queryPlanner"]["winningPlan"]["stage"])   # "COLLSCAN"
print(result["queryPlanner"]["namespace"])              # "mydb.people"

# executionStats shows what actually happened
stats = result["executionStats"]
print(stats["nReturned"])          # 2
print(stats["totalDocsExamined"])  # 3  (full collection — COLLSCAN examines everything)
print(stats["totalKeysExamined"])  # 0  (no index used)
print(stats["executionTimeMillis"])  # wall-clock milliseconds, e.g. 0

# The cursor is still usable
docs = list(cursor)   # returns the 2 matching documents
```

### Return structure

| Key | Type | Description |
| --- | ---- | ----------- |
| `queryPlanner.namespace` | `str` | `"db.collection"` full name |
| `queryPlanner.indexFilterSet` | `bool` | Always `False` |
| `queryPlanner.parsedQuery` | `dict` | The filter document as supplied |
| `queryPlanner.winningPlan.stage` | `str` | Always `"COLLSCAN"` |
| `queryPlanner.winningPlan.direction` | `str` | Always `"forward"` |
| `queryPlanner.winningPlan.filter` | `dict` | Present only when a non-empty filter was given |
| `queryPlanner.rejectedPlans` | `list` | Always `[]` |
| `executionStats.executionSuccess` | `bool` | Always `True` |
| `executionStats.nReturned` | `int` | Documents returned after skip and limit |
| `executionStats.executionTimeMillis` | `int` | Wall-clock time in milliseconds |
| `executionStats.totalKeysExamined` | `int` | Always `0` (no index scans) |
| `executionStats.totalDocsExamined` | `int` | Full collection size (COLLSCAN visits every document) |
| `executionStats.executionStages` | `dict` | Per-stage breakdown (single COLLSCAN stage) |
| `ok` | `float` | Always `1.0` |

`stage` is always `"COLLSCAN"` because Jumonji does not use indexes for query execution.
`totalDocsExamined` will always equal the collection size regardless of how selective the
filter is, which accurately reflects the cost of a full collection scan.

## Behaviour notes

- Each `JumonjiClient()` owns a private in-memory database. A file path raises
  `ConfigurationError` until the on-disk engines land (J09/J10).
- Stored values follow a PyMongo BSON round trip: tuples become lists, and aware
  datetimes become naive UTC truncated to milliseconds (`tz_aware=True` returns them as
  aware UTC). Types that BSON cannot encode raise `InvalidDocument`.
- Features PyMongo has but Jumonji does not implement yet raise
  `jumonji.errors.UnsupportedFeature` (also a `NotImplementedError`) instead of being
  ignored. The exception's `spec_id` names the spec item that will deliver it, for
  example `session=` → J20, `$push` → J05, `hint()` → J12.
- Networking-only connection options (timeouts, pool sizes, TLS, auth) are accepted and
  have no effect. Unknown options raise `ConfigurationError`.
- `drop_index` on a missing index or collection does nothing, as on mongod 9.0. Older
  servers raise `IndexNotFound` (27) or `NamespaceNotFound` (26). Per-version behaviour
  is spec item J07.

## Development

```bash
/opt/miniconda3/envs/test12/bin/pip install -r requirements.txt
/opt/miniconda3/envs/test12/bin/python -m pytest
/opt/miniconda3/envs/test12/bin/python -m mypy jumonji
```

`tests/test_tutorial.py` is the J01 acceptance test. It is the PyMongo 4.x tutorial with
only the import lines changed.

`tests/test_write_errors.py` is the J02 acceptance test. It covers 99 write scenarios.
By default it checks the error class and code recorded from mongod 9.0.2. To also compare
every outcome against a live server (class, code, `details`, message, result and the
documents left behind), point it at one. It uses and then drops a scratch database named
`jumonji_j02_diff`.

```bash
JUMONJI_TEST_MONGODB_URI=mongodb://localhost:27017 /opt/miniconda3/envs/test12/bin/python -m pytest tests/test_write_errors.py
```

`tests/test_query_corpus.py` is the J03 acceptance test. `tests/query_corpus.py`
generates 150 documents and 4,000 queries from a fixed seed. The documents mix every
supported BSON type, with nested documents and arrays. The queries use every J03
operator, including invalid queries that check error codes. mongod's answers are
recorded in `tests/fixtures/query_corpus_mongod.json`. The test passes when at least
99.5% of results (matching `_id`s, or the error code) equal mongod's. Every mismatch
must also be listed with a reason in `tests/query_known_gaps.py`, and that list is
currently empty. With `JUMONJI_TEST_MONGODB_URI` set, the test also compares against a
live server. After changing the generator, re-record the answers:

```bash
/opt/miniconda3/envs/test12/bin/python tests/query_corpus.py --record mongodb://localhost:27017
```
