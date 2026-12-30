import pytest

from jumonji import JumonjiClient
from jumonji.errors import OperationFailure


@pytest.fixture
def posts():
    collection = JumonjiClient().db.posts
    collection.insert_one({"_id": 1, "title": "x", "tags": ["a", "b", "c", "d"]})
    return collection


@pytest.mark.parametrize(
    "arg, expected",
    [
        (2, ["a", "b"]),
        (-2, ["c", "d"]),
        (0, []),
        (10, ["a", "b", "c", "d"]),
        ([1, 2], ["b", "c"]),
        ([-3, 2], ["b", "c"]),
        ([-10, 1], ["a"]),
        ([10, 1], []),
    ],
)
def test_slice(posts, arg, expected):
    doc = posts.find_one({}, {"tags": {"$slice": arg}})
    assert doc == {"_id": 1, "title": "x", "tags": expected}


def test_with_inclusion_and_exclusion(posts):
    sliced = {"$slice": 1}
    assert posts.find_one({}, {"title": 1, "tags": sliced}) == {"_id": 1, "title": "x", "tags": ["a"]}
    assert posts.find_one({}, {"title": 0, "tags": sliced}) == {"_id": 1, "tags": ["a"]}
    assert posts.find_one({}, {"_id": 0, "tags": sliced}) == {"title": "x", "tags": ["a"]}


def test_stored_document_is_not_changed(posts):
    posts.find_one({}, {"tags": {"$slice": 1}})
    assert posts.find_one({})["tags"] == ["a", "b", "c", "d"]


def test_dotted_path_through_array():
    collection = JumonjiClient().db.items
    collection.insert_one({"_id": 1, "a": [{"b": [1, 2]}, {"b": [3, 4]}, 5]})
    doc = collection.find_one({}, {"a.b": {"$slice": 1}})
    assert doc == {"_id": 1, "a": [{"b": [1]}, {"b": [3]}, 5]}


def test_invalid_limit(posts):
    with pytest.raises(OperationFailure):
        posts.find_one({}, {"tags": {"$slice": [1, 0]}})

@pytest.mark.parametrize("arg", [float("nan"), float("inf")])
def test_non_finite_number(posts, arg):
    with pytest.raises(OperationFailure):
        posts.find_one({}, {"tags": {"$slice": arg}})