import pytest

from jumonji import JumonjiClient
from jumonji.errors import OperationFailure


@pytest.fixture
def posts():
    collection = JumonjiClient().db.posts
    collection.insert_one(
        {"_id": 1, "title": "x", "scores": [55, 82, 91], "items": [{"n": "a", "q": 1}, {"n": "b", "q": 5}]}
    )
    return collection


def test_elem_match(posts):
    doc = posts.find_one({}, {"scores": {"$elemMatch": {"$gt": 80}}})
    assert doc == {"_id": 1, "scores": [82]}
    doc = posts.find_one({}, {"title": 1, "items": {"$elemMatch": {"q": {"$gt": 2}}}})
    assert doc == {"_id": 1, "title": "x", "items": [{"n": "b", "q": 5}]}


def test_elem_match_without_match_omits_field(posts):
    assert posts.find_one({}, {"scores": {"$elemMatch": {"$gt": 100}}}) == {"_id": 1}


def test_positional(posts):
    assert posts.find_one({"scores": {"$gt": 80}}, {"scores.$": 1}) == {"_id": 1, "scores": [82]}
    doc = posts.find_one({"items.n": "b"}, {"_id": 0, "items.$": 1})
    assert doc == {"items": [{"n": "b", "q": 5}]}


def test_find_one_and_update(posts):
    doc = posts.find_one_and_update(
        {"scores": 91}, {"$set": {"title": "y"}}, projection={"scores.$": 1}
    )
    assert doc == {"_id": 1, "scores": [91]}


@pytest.mark.parametrize(
    "query, projection",
    [
        ({}, {"scores.$": 1}),
        ({}, {"title": 0, "scores": {"$elemMatch": {"$gt": 1}}}),
        ({}, {"a.b": {"$elemMatch": {"$gt": 1}}}),
    ],
)
def test_invalid(posts, query, projection):
    with pytest.raises(OperationFailure):
        posts.find_one(query, projection)