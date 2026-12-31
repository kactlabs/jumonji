"""Tests for Cursor.explain() — query execution diagnostics."""

from __future__ import annotations

from typing import Any

import pytest

import jumonji
from jumonji import JumonjiClient


# --------------------------------------------------------------------------- fixtures


@pytest.fixture
def client() -> JumonjiClient:
    return JumonjiClient()


@pytest.fixture
def coll(client: JumonjiClient) -> Any:
    return client.testdb.explain_coll


@pytest.fixture
def populated(coll: Any) -> Any:
    coll.insert_many([
        {"_id": 1, "name": "alice", "age": 30, "city": "London"},
        {"_id": 2, "name": "bob",   "age": 25, "city": "Paris"},
        {"_id": 3, "name": "carol", "age": 35, "city": "London"},
        {"_id": 4, "name": "dave",  "age": 28, "city": "Berlin"},
        {"_id": 5, "name": "eve",   "age": 22, "city": "London"},
    ])
    return coll


# --------------------------------------------------------------------------- helpers


def _stats(result: dict) -> dict:
    return result["executionStats"]


def _planner(result: dict) -> dict:
    return result["queryPlanner"]


def _stage(result: dict) -> str:
    return _planner(result)["winningPlan"]["stage"]


# --------------------------------------------------------------------------- shape tests


class TestExplainShape:
    """The returned dict must have the expected top-level structure."""

    def test_top_level_keys(self, populated: Any) -> None:
        result = populated.find().explain()
        assert set(result.keys()) == {"queryPlanner", "executionStats", "ok"}

    def test_ok_is_1(self, populated: Any) -> None:
        assert populated.find().explain()["ok"] == 1.0

    def test_query_planner_keys(self, populated: Any) -> None:
        qp = _planner(populated.find().explain())
        assert "namespace" in qp
        assert "indexFilterSet" in qp
        assert "parsedQuery" in qp
        assert "winningPlan" in qp
        assert "rejectedPlans" in qp

    def test_execution_stats_keys(self, populated: Any) -> None:
        es = _stats(populated.find().explain())
        assert "executionSuccess" in es
        assert "nReturned" in es
        assert "executionTimeMillis" in es
        assert "totalKeysExamined" in es
        assert "totalDocsExamined" in es
        assert "executionStages" in es

    def test_execution_stages_keys(self, populated: Any) -> None:
        stage = _stats(populated.find().explain())["executionStages"]
        assert "stage" in stage
        assert "nReturned" in stage
        assert "docsExamined" in stage
        assert "direction" in stage


# --------------------------------------------------------------------------- stage accuracy


class TestCollscan:
    """Jumonji has no index-based execution; every plan must report COLLSCAN."""

    def test_winning_plan_is_collscan(self, populated: Any) -> None:
        assert _stage(populated.find().explain()) == "COLLSCAN"

    def test_execution_stage_is_collscan(self, populated: Any) -> None:
        stage = _stats(populated.find().explain())["executionStages"]["stage"]
        assert stage == "COLLSCAN"

    def test_no_rejected_plans(self, populated: Any) -> None:
        assert _planner(populated.find().explain())["rejectedPlans"] == []

    def test_index_filter_set_false(self, populated: Any) -> None:
        assert _planner(populated.find().explain())["indexFilterSet"] is False

    def test_total_keys_examined_zero(self, populated: Any) -> None:
        assert _stats(populated.find().explain())["totalKeysExamined"] == 0


# --------------------------------------------------------------------------- namespace


class TestNamespace:
    def test_namespace_is_full_name(self, populated: Any) -> None:
        assert _planner(populated.find().explain())["namespace"] == populated.full_name

    def test_namespace_format(self, client: JumonjiClient) -> None:
        coll = client.mydb.mycoll
        coll.insert_one({"x": 1})
        ns = _planner(coll.find().explain())["namespace"]
        assert ns == "mydb.mycoll"


# --------------------------------------------------------------------------- empty collection


class TestEmptyCollection:
    def test_explain_empty_collection(self, coll: Any) -> None:
        result = coll.find().explain()
        assert result["ok"] == 1.0
        assert _stage(result) == "COLLSCAN"
        assert _stats(result)["nReturned"] == 0
        assert _stats(result)["totalDocsExamined"] == 0

    def test_explain_empty_with_filter(self, coll: Any) -> None:
        result = coll.find({"x": 99}).explain()
        assert _stats(result)["nReturned"] == 0
        assert _stats(result)["totalDocsExamined"] == 0

    def test_explain_on_nonexistent_collection(self, client: JumonjiClient) -> None:
        result = client.ghostdb.ghostcoll.find().explain()
        assert _stats(result)["nReturned"] == 0
        assert _stats(result)["totalDocsExamined"] == 0
        assert result["ok"] == 1.0


# --------------------------------------------------------------------------- document counts


class TestDocumentCounts:
    def test_total_docs_examined_equals_collection_size(self, populated: Any) -> None:
        # No filter: every stored document is examined.
        result = populated.find().explain()
        assert _stats(result)["totalDocsExamined"] == 5

    def test_n_returned_no_filter(self, populated: Any) -> None:
        result = populated.find().explain()
        assert _stats(result)["nReturned"] == 5

    def test_n_returned_with_filter(self, populated: Any) -> None:
        result = populated.find({"city": "London"}).explain()
        # 3 docs match, all 5 are examined (COLLSCAN)
        assert _stats(result)["nReturned"] == 3
        assert _stats(result)["totalDocsExamined"] == 5

    def test_n_returned_no_matches(self, populated: Any) -> None:
        result = populated.find({"city": "Tokyo"}).explain()
        assert _stats(result)["nReturned"] == 0
        assert _stats(result)["totalDocsExamined"] == 5

    def test_n_returned_exact_match(self, populated: Any) -> None:
        result = populated.find({"_id": 1}).explain()
        assert _stats(result)["nReturned"] == 1

    def test_docs_examined_matches_collection_size_with_filter(self, populated: Any) -> None:
        # Even with a selective filter, examined count is the whole collection.
        result = populated.find({"age": {"$gt": 100}}).explain()
        assert _stats(result)["totalDocsExamined"] == 5
        assert _stats(result)["nReturned"] == 0


# --------------------------------------------------------------------------- skip and limit


class TestSkipAndLimit:
    def test_limit_reduces_n_returned(self, populated: Any) -> None:
        result = populated.find().limit(2).explain()
        assert _stats(result)["nReturned"] == 2
        # Still examines all 5 (COLLSCAN)
        assert _stats(result)["totalDocsExamined"] == 5

    def test_skip_reduces_n_returned(self, populated: Any) -> None:
        result = populated.find().skip(3).explain()
        assert _stats(result)["nReturned"] == 2

    def test_skip_and_limit_together(self, populated: Any) -> None:
        result = populated.find().skip(1).limit(2).explain()
        assert _stats(result)["nReturned"] == 2

    def test_skip_beyond_collection(self, populated: Any) -> None:
        result = populated.find().skip(100).explain()
        assert _stats(result)["nReturned"] == 0

    def test_limit_larger_than_matching(self, populated: Any) -> None:
        # Only 3 match; limit=10 should return 3, not 10.
        result = populated.find({"city": "London"}).limit(10).explain()
        assert _stats(result)["nReturned"] == 3

    def test_negative_limit(self, populated: Any) -> None:
        # PyMongo treats negative limit like a positive one (closes cursor after batch).
        result = populated.find().limit(-2).explain()
        assert _stats(result)["nReturned"] == 2


# --------------------------------------------------------------------------- filter in plan


class TestFilterInPlan:
    def test_no_filter_key_absent_from_winning_plan(self, populated: Any) -> None:
        # An empty filter ({}) should not add a 'filter' key to the plan.
        plan = _planner(populated.find().explain())["winningPlan"]
        assert "filter" not in plan

    def test_filter_present_in_winning_plan(self, populated: Any) -> None:
        plan = _planner(populated.find({"city": "London"}).explain())["winningPlan"]
        assert "filter" in plan
        assert plan["filter"] == {"city": "London"}

    def test_parsed_query_matches_filter(self, populated: Any) -> None:
        f = {"age": {"$gt": 25}}
        result = populated.find(f).explain()
        assert _planner(result)["parsedQuery"] == f

    def test_empty_filter_gives_empty_parsed_query(self, populated: Any) -> None:
        result = populated.find().explain()
        assert _planner(result)["parsedQuery"] == {}


# --------------------------------------------------------------------------- timing


class TestTiming:
    def test_execution_time_is_non_negative(self, populated: Any) -> None:
        ms = _stats(populated.find().explain())["executionTimeMillis"]
        assert isinstance(ms, int)
        assert ms >= 0

    def test_execution_time_millis_estimate_in_stage(self, populated: Any) -> None:
        est = _stats(populated.find().explain())["executionStages"]["executionTimeMillisEstimate"]
        assert isinstance(est, int)
        assert est >= 0


# --------------------------------------------------------------------------- cursor preservation


class TestCursorPreservation:
    def test_explain_does_not_consume_cursor(self, populated: Any) -> None:
        cursor = populated.find({"city": "London"})
        explain_result = cursor.explain()
        # Cursor is still usable.
        docs = list(cursor)
        assert len(docs) == 3
        assert explain_result["ok"] == 1.0

    def test_explain_before_iteration(self, populated: Any) -> None:
        cursor = populated.find({"age": {"$gt": 24}})
        result = cursor.explain()
        assert _stats(result)["nReturned"] == 4  # ages 25, 28, 30, 35
        assert len(list(cursor)) == 4

    def test_explain_idempotent(self, populated: Any) -> None:
        cursor = populated.find()
        r1 = cursor.explain()
        r2 = cursor.explain()
        assert r1["executionStats"]["nReturned"] == r2["executionStats"]["nReturned"]
        assert r1["executionStats"]["totalDocsExamined"] == r2["executionStats"]["totalDocsExamined"]

    def test_explain_does_not_modify_collection(self, populated: Any) -> None:
        before = list(populated.find())
        populated.find({"city": "London"}).explain()
        after = list(populated.find())
        assert before == after

    def test_cursor_still_works_after_explain(self, populated: Any) -> None:
        cursor = populated.find().sort("age", jumonji.ASCENDING)
        cursor.explain()
        docs = list(cursor)
        ages = [d["age"] for d in docs]
        assert ages == sorted(ages)


# --------------------------------------------------------------------------- execution success flag


class TestExecutionSuccess:
    def test_execution_success_true(self, populated: Any) -> None:
        assert _stats(populated.find().explain())["executionSuccess"] is True

    def test_execution_success_on_empty(self, coll: Any) -> None:
        assert _stats(coll.find().explain())["executionSuccess"] is True


# --------------------------------------------------------------------------- direction field


class TestDirection:
    def test_winning_plan_direction_forward(self, populated: Any) -> None:
        plan = _planner(populated.find().explain())["winningPlan"]
        assert plan["direction"] == "forward"

    def test_execution_stage_direction_forward(self, populated: Any) -> None:
        stage = _stats(populated.find().explain())["executionStages"]
        assert stage["direction"] == "forward"


# --------------------------------------------------------------------------- sorting with skip and limit


class TestSortWithSkipAndLimit:
    """Sort interacts with skip/limit: sort happens first, then skip/limit is applied
    to the sorted result.  explain() must follow the same order as __execute()."""

    def test_sort_then_limit_n_returned(self, populated: Any) -> None:
        # Sorted by age ASC, limit 2 → ages 22, 25
        result = populated.find().sort("age", jumonji.ASCENDING).limit(2).explain()
        assert _stats(result)["nReturned"] == 2
        # Still examines all 5
        assert _stats(result)["totalDocsExamined"] == 5

    def test_sort_then_skip_n_returned(self, populated: Any) -> None:
        # 5 docs sorted, skip 3 → 2 remain
        result = populated.find().sort("age", jumonji.ASCENDING).skip(3).explain()
        assert _stats(result)["nReturned"] == 2

    def test_sort_skip_limit_combined(self, populated: Any) -> None:
        # Sort ASC, skip 1, limit 2 → 2 docs
        result = populated.find().sort("age", jumonji.ASCENDING).skip(1).limit(2).explain()
        assert _stats(result)["nReturned"] == 2

    def test_sort_skip_limit_matches_iteration(self, populated: Any) -> None:
        """explain()'s nReturned must equal the number of docs a real iteration produces."""
        cursor = populated.find({"city": "London"}).sort("age", jumonji.ASCENDING).skip(1).limit(1)
        explain_result = cursor.explain()
        real_docs = list(cursor)
        assert _stats(explain_result)["nReturned"] == len(real_docs)

    def test_sort_skip_beyond_all_matches(self, populated: Any) -> None:
        # Only 3 London docs; skip 10 after sort → 0
        result = populated.find({"city": "London"}).sort("age", jumonji.ASCENDING).skip(10).explain()
        assert _stats(result)["nReturned"] == 0
        assert _stats(result)["totalDocsExamined"] == 5

    def test_sort_descending_with_limit(self, populated: Any) -> None:
        result = populated.find().sort("age", jumonji.DESCENDING).limit(3).explain()
        assert _stats(result)["nReturned"] == 3

    def test_explain_nreturned_matches_iteration_no_filter(self, populated: Any) -> None:
        """Baseline: no filter, sort + skip + limit, explain must agree with iteration."""
        cursor = populated.find().sort("name", jumonji.ASCENDING).skip(2).limit(2)
        result = cursor.explain()
        real_docs = list(cursor)
        assert _stats(result)["nReturned"] == len(real_docs)

    def test_explain_nreturned_matches_iteration_with_filter(self, populated: Any) -> None:
        """Filter + sort + skip + limit: explain nReturned must equal iteration count."""
        cursor = (
            populated.find({"age": {"$gte": 25}})
            .sort("age", jumonji.DESCENDING)
            .skip(1)
            .limit(2)
        )
        result = cursor.explain()
        real_docs = list(cursor)
        assert _stats(result)["nReturned"] == len(real_docs)


# --------------------------------------------------------------------------- executionStages docsExamined consistency


class TestExecutionStagesConsistency:
    """executionStages.docsExamined and executionStats.totalDocsExamined must agree."""

    def test_stage_docs_examined_matches_top_level(self, populated: Any) -> None:
        result = populated.find({"city": "London"}).explain()
        assert (
            _stats(result)["executionStages"]["docsExamined"]
            == _stats(result)["totalDocsExamined"]
        )

    def test_stage_n_returned_matches_top_level(self, populated: Any) -> None:
        result = populated.find({"city": "London"}).limit(2).explain()
        assert (
            _stats(result)["executionStages"]["nReturned"]
            == _stats(result)["nReturned"]
        )

    def test_stage_docs_examined_empty_collection(self, coll: Any) -> None:
        result = coll.find().explain()
        assert _stats(result)["executionStages"]["docsExamined"] == 0
        assert _stats(result)["totalDocsExamined"] == 0

    """Existing cursor behaviour must continue working unchanged."""

    def test_find_and_iterate(self, populated: Any) -> None:
        docs = list(populated.find({"city": "London"}))
        assert len(docs) == 3

    def test_sort(self, populated: Any) -> None:
        docs = list(populated.find().sort("age", jumonji.ASCENDING))
        assert [d["age"] for d in docs] == [22, 25, 28, 30, 35]

    def test_limit(self, populated: Any) -> None:
        assert len(list(populated.find().limit(2))) == 2

    def test_skip(self, populated: Any) -> None:
        assert len(list(populated.find().skip(4))) == 1

    def test_count(self, populated: Any) -> None:
        assert populated.count_documents({"city": "London"}) == 3

    def test_distinct(self, populated: Any) -> None:
        cities = populated.distinct("city")
        assert set(cities) == {"London", "Paris", "Berlin"}
