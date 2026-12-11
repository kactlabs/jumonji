# jumonji

Jumonji is an embedded, serverless document database for Python that is compatible with
MongoDB. You get a PyMongo-style client with no `mongod` process to run.

The spec is `Jumonji-library-spec-1FS32.pdf` (items J01–J32). This README tracks what is
implemented.

## Status

| Item | Status |
| ---- | ------ |
| J01 PyMongo-shaped `JumonjiClient`, `Database`, `Collection`, `Cursor` | Done (in-memory store) |
| J02–J32 | Not started |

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
  `delete_many`, `distinct`, `create_index`, `create_indexes`, `drop_index`,
  `drop_indexes`, `list_indexes`, `index_information`, `drop`, `rename`, `options`.
- **Cursor**: iteration, `next`, `to_list`, `sort`, `skip`, `limit`, `batch_size`,
  `max_time_ms`, `comment`, `allow_disk_use`, `clone`, `rewind`, `close`, `distinct`,
  `cursor[i]` and `cursor[a:b]`.
- **Query operators**: `$eq $ne $gt $gte $lt $lte $in $nin $exists $not $regex/$options
  $size $all $and $or $nor $comment`, dotted paths, array matching and BSON type ordering.
- **Update operators**: `$set $unset $inc $setOnInsert`, plus upserts.
- **Projections**: inclusion and exclusion, including dotted paths.
- **Indexes**: single-field and compound index metadata, with unique indexes enforced
  (`DuplicateKeyError`, code 11000).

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

## Development

```bash
/opt/miniconda3/envs/test12/bin/pip install -r requirements.txt
/opt/miniconda3/envs/test12/bin/python -m pytest
/opt/miniconda3/envs/test12/bin/python -m mypy jumonji
```

`tests/test_tutorial.py` is the J01 acceptance test. It is the PyMongo 4.x tutorial with
only the import lines changed.
