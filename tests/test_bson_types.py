"""J04 BSON value types: Int64, Decimal128, MinKey, MaxKey and Timestamp."""

from __future__ import annotations

import decimal
import random
from typing import Any

import pytest

import jumonji
from jumonji import Decimal128, Int64, MaxKey, MinKey, Timestamp

DECIMAL_STRINGS = [
    "0", "-0", "1", "-1", "1.0", "1.00", "0.1", "-0.000", "1E+3", "1E-6143", "NaN",
    "-NaN", "Infinity", "-Infinity", "9.999999999999999999999999999999999E+6144",
    "1234567890123456789012345678901234", "0.000001", "1E-6176", "-1.5E+100", "12345.6789",
]


@pytest.mark.parametrize("text", DECIMAL_STRINGS)
def test_decimal128_matches_bson_package(text: str) -> None:
    bson = pytest.importorskip("bson")
    ours, theirs = Decimal128(text), bson.Decimal128(text)
    assert ours.bid == theirs.bid
    assert str(ours) == str(theirs)
    assert repr(ours) == repr(theirs)
    assert Decimal128.from_bid(theirs.bid) == ours
    assert str(ours.to_decimal()) == str(theirs.to_decimal())


def test_decimal128_random_round_trip_matches_bson() -> None:
    bson = pytest.importorskip("bson")
    rng = random.Random(4)
    for _ in range(2000):
        digits = "".join(rng.choice("0123456789") for _ in range(rng.randint(1, 34)))
        text = f"{rng.choice(['', '-'])}{digits}E{rng.randint(-6176 + 34, 6111)}"
        assert Decimal128(text).bid == bson.Decimal128(text).bid, text
        assert str(Decimal128.from_bid(bson.Decimal128(text).bid)) == str(bson.Decimal128(text))


def test_decimal128_rejects_inexact_values() -> None:
    with pytest.raises(decimal.Inexact):
        Decimal128("1.23456789012345678901234567890123456")


@pytest.fixture()
def coll() -> Any:
    return jumonji.JumonjiClient().db.types


def test_int64_keeps_its_type(coll: Any) -> None:
    coll.insert_one({"_id": 1, "small_long": Int64(5), "int": 5, "big": 2**40})
    doc = coll.find_one()
    assert isinstance(doc["small_long"], Int64)
    assert type(doc["int"]) is int
    assert [d["_id"] for d in coll.find({"small_long": {"$type": "long"}})] == [1]
    assert [d["_id"] for d in coll.find({"int": {"$type": "long"}})] == []
    assert [d["_id"] for d in coll.find({"big": {"$type": "long"}})] == [1]


def test_numbers_compare_exactly_across_types(coll: Any) -> None:
    coll.insert_many(
        [
            {"_id": "int", "v": 1},
            {"_id": "long", "v": Int64(1)},
            {"_id": "double", "v": 1.0},
            {"_id": "decimal", "v": Decimal128("1.00")},
            {"_id": "dec0.1", "v": Decimal128("0.1")},
            {"_id": "double0.1", "v": 0.1},
            {"_id": "nan", "v": float("nan")},
            {"_id": "decnan", "v": Decimal128("NaN")},
        ]
    )
    assert sorted(d["_id"] for d in coll.find({"v": 1})) == ["decimal", "double", "int", "long"]
    assert sorted(d["_id"] for d in coll.find({"v": Decimal128("NaN")})) == ["decnan", "nan"]
    # Decimal128("0.1") is exactly 0.1; the double 0.1 is slightly larger.
    assert [d["_id"] for d in coll.find({"v": {"$lt": 0.1}})] == ["dec0.1"]
    order = [d["_id"] for d in coll.find().sort([("v", 1), ("_id", 1)])]
    assert order == ["decnan", "nan", "dec0.1", "double0.1", "decimal", "double", "int", "long"]


def test_min_and_max_key_bracket_everything(coll: Any) -> None:
    coll.insert_many(
        [{"_id": 1, "v": MaxKey()}, {"_id": 2, "v": None}, {"_id": 3, "v": MinKey()}, {"_id": 4, "v": []}]
    )
    assert [d["_id"] for d in coll.find().sort("v", 1)] == [3, 4, 2, 1]


def test_empty_timestamp_is_replaced_on_insert(coll: Any) -> None:
    coll.insert_one({"_id": 1, "ts": Timestamp(0, 0), "nested": {"ts": Timestamp(0, 0)}})
    doc = coll.find_one()
    assert doc["ts"].time > 0
    assert doc["nested"]["ts"] == Timestamp(0, 0)


def test_inc_promotes_like_mongod(coll: Any) -> None:
    coll.insert_many(
        [{"_id": "int", "v": 1}, {"_id": "max", "v": 2**31 - 1}, {"_id": "long", "v": Int64(1)},
         {"_id": "double", "v": 1.0}, {"_id": "dec", "v": Decimal128("1")}]
    )
    coll.update_many({}, {"$inc": {"v": 1}})
    got = {d["_id"]: d["v"] for d in coll.find()}
    assert type(got["int"]) is int and got["int"] == 2
    assert isinstance(got["max"], Int64) and got["max"] == 2**31
    assert isinstance(got["long"], Int64)
    assert got["double"] == 2.0
    assert got["dec"] == Decimal128("2")
    coll.update_one({"_id": "double"}, {"$inc": {"v": Decimal128("1")}})
    assert str(coll.find_one({"_id": "double"})["v"]) == "3.00000000000000"


def test_parallel_arrays_and_ambiguous_paths_raise_mongod_codes(coll: Any) -> None:
    coll.insert_one({"_id": 1, "a": [1, 2], "b": [3]})
    with pytest.raises(jumonji.errors.OperationFailure) as parallel:
        list(coll.find().sort([("a", 1), ("b", 1)]))
    assert parallel.value.code == 2
    coll.insert_one({"_id": 2, "p": [{"0": 1}]})
    with pytest.raises(jumonji.errors.OperationFailure) as ambiguous:
        list(coll.find({"_id": 2}).sort("p.0", 1))
    assert ambiguous.value.code == 16746


def test_natural_order(coll: Any) -> None:
    coll.insert_many([{"_id": i} for i in (3, 1, 2)])
    assert [d["_id"] for d in coll.find().sort("$natural", -1)] == [2, 1, 3]
