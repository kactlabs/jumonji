"""J01 acceptance: the PyMongo 4.x tutorial runs unchanged apart from the import lines.

Source: https://github.com/mongodb/mongo-python-driver/blob/4.10.1/doc/tutorial.rst
The only edits are the imports:
    import pymongo                       -> import jumonji as pymongo
    from pymongo import MongoClient      -> from jumonji import MongoClient
    from bson.objectid import ObjectId   -> from jumonji.objectid import ObjectId
    pymongo.errors.DuplicateKeyError     -> jumonji.errors.DuplicateKeyError (via alias)
"""

import datetime
import pprint

import pytest

import jumonji as pymongo
from jumonji import MongoClient
from jumonji.objectid import ObjectId


def test_pymongo_tutorial() -> None:
    # testsetup
    client = MongoClient()
    client.drop_database("test-database")

    # Making a Connection with MongoClient
    client = MongoClient()
    client = MongoClient("localhost", 27017)
    client = MongoClient("mongodb://localhost:27017/")

    # Getting a Database
    db = client.test_database
    db = client["test-database"]

    # Getting a Collection
    collection = db.test_collection
    collection = db["test-collection"]
    assert collection.full_name == "test-database.test-collection"

    # Documents
    post = {
        "author": "Mike",
        "text": "My first blog post!",
        "tags": ["mongodb", "python", "pymongo"],
        "date": datetime.datetime.now(tz=datetime.timezone.utc),
    }

    # Inserting a Document
    posts = db.posts
    post_id = posts.insert_one(post).inserted_id
    assert isinstance(post_id, ObjectId)
    assert repr(post_id).startswith("ObjectId('")
    assert db.list_collection_names() == ["posts"]

    # Getting a Single Document With find_one
    first = posts.find_one()
    pprint.pformat(first)
    assert first is not None
    assert sorted(first) == ["_id", "author", "date", "tags", "text"]
    assert first["_id"] == post_id
    assert first["tags"] == ["mongodb", "python", "pymongo"]
    assert isinstance(first["date"], datetime.datetime) and first["date"].tzinfo is None

    assert posts.find_one({"author": "Mike"}) == first
    assert posts.find_one({"author": "Eliot"}) is None

    # Querying By ObjectId
    assert posts.find_one({"_id": post_id}) == first
    post_id_as_str = str(post_id)
    assert posts.find_one({"_id": post_id_as_str}) is None
    assert client.db.collection.find_one({"_id": ObjectId(post_id_as_str)}) is None
    assert posts.find_one({"_id": ObjectId(post_id_as_str)}) == first

    # Bulk Inserts
    new_posts = [
        {
            "author": "Mike",
            "text": "Another post!",
            "tags": ["bulk", "insert"],
            "date": datetime.datetime(2009, 11, 12, 11, 14),
        },
        {
            "author": "Eliot",
            "title": "MongoDB is fun",
            "text": "and pretty easy too!",
            "date": datetime.datetime(2009, 11, 10, 10, 45),
        },
    ]
    result = posts.insert_many(new_posts)
    assert len(result.inserted_ids) == 2
    assert all(isinstance(i, ObjectId) for i in result.inserted_ids)

    # Querying for More Than One Document
    texts = [p["text"] for p in posts.find()]
    assert texts == ["My first blog post!", "Another post!", "and pretty easy too!"]
    assert [p["text"] for p in posts.find({"author": "Mike"})] == [
        "My first blog post!",
        "Another post!",
    ]

    # Counting
    assert posts.count_documents({}) == 3
    assert posts.count_documents({"author": "Mike"}) == 2

    # Range Queries
    d = datetime.datetime(2009, 11, 12, 12)
    ranged = list(posts.find({"date": {"$lt": d}}).sort("author"))
    assert [(p["author"], p["text"]) for p in ranged] == [
        ("Eliot", "and pretty easy too!"),
        ("Mike", "Another post!"),
    ]

    # Indexing
    result = db.profiles.create_index([("user_id", pymongo.ASCENDING)], unique=True)
    assert result == "user_id_1"
    assert sorted(list(db.profiles.index_information())) == ["_id_", "user_id_1"]

    user_profiles = [{"user_id": 211, "name": "Luke"}, {"user_id": 212, "name": "Ziltoid"}]
    result = db.profiles.insert_many(user_profiles)

    new_profile = {"user_id": 213, "name": "Drew"}
    duplicate_profile = {"user_id": 212, "name": "Tommy"}
    result = db.profiles.insert_one(new_profile)  # This is fine.
    with pytest.raises(pymongo.errors.DuplicateKeyError) as excinfo:
        result = db.profiles.insert_one(duplicate_profile)
    assert excinfo.value.code == 11000
    assert "E11000 duplicate key error" in str(excinfo.value)
    assert "user_id_1" in str(excinfo.value)
