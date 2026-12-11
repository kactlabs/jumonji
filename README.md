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
| J03–J32 | Not started |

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
  `drop_indexes`, `list_indexes`, `index_information`, `drop`, `rename`, `options`.
- **Bulk requests**: `InsertOne`, `UpdateOne`, `UpdateMany`, `ReplaceOne`, `DeleteOne`,
  `DeleteMany` (import them from `jumonji`).
- **Cursor**: iteration, `next`, `to_list`, `sort`, `skip`, `limit`, `batch_size`,
  `max_time_ms`, `comment`, `allow_disk_use`, `clone`, `rewind`, `close`, `distinct`,
  `cursor[i]` and `cursor[a:b]`.
- **Query operators**: `$eq $ne $gt $gte $lt $lte $in $nin $exists $not $regex/$options
  $size $all $and $or $nor $comment`, dotted paths, array matching and BSON type ordering.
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
