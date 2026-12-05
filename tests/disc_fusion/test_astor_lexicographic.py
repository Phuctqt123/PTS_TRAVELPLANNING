from unittest import TestCase

from app.disc_fusion.core.astor_budget import read_group_trip_budget
from app.disc_fusion.core.astor_handoff import prepare_astor_input
from app.disc_fusion.core.astor_lexicographic import CandidateFacts, rank_completed_plans
from app.disc_fusion.core.preference_constraint_fusion import PreferenceConstraintFusion
from app.disc_fusion.models.schemas import CATEGORY_ORDER


def handoff_for(*requirements, legacy_cap: bool = True):
    profile = {"user_id": "1", "category_weights": dict.fromkeys(CATEGORY_ORDER, 0.2)}
    request = {
        "request_id": "astor-pilot",
        "user_id": "1",
        "trip_context": {
            "destination": "Hà Nội",
            "duration_days": 2,
            "party_size": 2,
        },
        "requirements": requirements,
    }
    if legacy_cap:
        request["trip_context"]["budget"] = {"amount": 8_500_000, "currency": "VND", "scope": "per_group"}
    return prepare_astor_input(PreferenceConstraintFusion().fuse(profile, request))


ARCHITECTURE = dict(id="architecture", target="visit_type", operator="contains",
                    value="architecture", modality="prefer", category="attractions")
DISTANCE = dict(id="distance", target="travel_distance", operator="lte",
                value=40, unit="km", modality="prefer", category="local_mobility")
TARGET = dict(id="budget_target", target="total_cost", operator="lte", value=7_500_000,
              unit="VND", modality="prefer", measurement_scope="per_group", period="per_trip")
SEAFOOD = dict(id="seafood", target="cuisine", operator="contains",
               value="seafood", modality="prefer", category="restaurants")


class TestAstorLexicographic(TestCase):
    def test_confirmed_soft_constraints_with_unknown_order_share_one_tier(self):
        handoff = handoff_for(ARCHITECTURE, DISTANCE)
        plans = [
            CandidateFacts(candidate_id="A", total_cost_vnd=7_800_000, distance_km=65,
                           visit_types={"architecture"}),
            CandidateFacts(candidate_id="B", total_cost_vnd=7_600_000, distance_km=30,
                           visit_types=set()),
        ]

        result = rank_completed_plans(handoff, plans)
        self.assertEqual(result.soft_tiers, (("architecture", "distance"),))
        self.assertEqual(result.scores, {"A": (1, 7_800_000), "B": (1, 7_600_000)})
        self.assertEqual(result.winner, "B")
        self.assertEqual(rank_completed_plans(handoff, plans, soft_tiers=[["architecture"], ["distance"]]).winner, "A")
        self.assertEqual(rank_completed_plans(handoff, plans, soft_tiers=[["distance"], ["architecture"]]).winner, "B")

    def test_group_budget_cap_and_soft_target_survive_fusion(self):
        handoff = handoff_for(TARGET, SEAFOOD)
        by_id = {p["constraint_id"]: p for p in handoff.constraint_candidates}
        self.assertEqual(by_id["CTX_BUDGET"]["normalized_value"], "8500000")
        self.assertEqual(by_id["CTX_BUDGET"]["modality_evidence"], "must")
        self.assertEqual(by_id["budget_target"]["normalized_value"], "7500000")
        self.assertEqual(by_id["budget_target"]["modality_evidence"], "prefer")
        plans = [
            CandidateFacts(candidate_id="A", total_cost_vnd=7_400_000, cuisines=set()),
            CandidateFacts(candidate_id="B", total_cost_vnd=7_500_000, cuisines={"seafood"}),
            CandidateFacts(candidate_id="C", total_cost_vnd=8_000_000, cuisines={"seafood"}),
            CandidateFacts(candidate_id="D", total_cost_vnd=8_500_000, cuisines={"seafood"}),
            CandidateFacts(candidate_id="E", total_cost_vnd=8_500_001, cuisines={"seafood"}),
        ]
        result = rank_completed_plans(handoff, plans, soft_tiers=[["budget_target"], ["seafood"]])

        self.assertEqual(result.winner, "B")
        self.assertEqual(result.scores, {
            "A": (0, 1, 7_400_000), "B": (0, 0, 7_500_000),
            "C": (1, 0, 8_000_000), "D": (1, 0, 8_500_000),
        })
        self.assertEqual(result.rejected, {"E": ("hard:CTX_BUDGET",)})

    def test_distinguishes_missing_hard_fact_from_observed_violation(self):
        handoff = handoff_for({**SEAFOOD, "modality": "must"})
        result = rank_completed_plans(handoff, [
            CandidateFacts(candidate_id="unknown", total_cost_vnd=7_000_000),
            CandidateFacts(candidate_id="absent", total_cost_vnd=7_000_000, cuisines=set()),
        ])
        self.assertIsNone(result.winner)
        self.assertEqual(result.rejected, {"unknown": ("missing:seafood",), "absent": ("hard:seafood",)})

    def test_per_person_cap_is_not_treated_as_group_cap(self):
        handoff = handoff_for({**TARGET, "measurement_scope": "per_person", "modality": "must"})
        with self.assertRaisesRegex(ValueError, "explicit group trip budget"):
            rank_completed_plans(handoff, [])

    def test_unknown_hardness_requires_clarification(self):
        handoff = handoff_for({**SEAFOOD, "modality": "unspecified"})
        with self.assertRaisesRegex(ValueError, "established hard or soft modality"):
            rank_completed_plans(handoff, [])

    def test_explicit_order_cannot_skip_a_preference(self):
        handoff = handoff_for(ARCHITECTURE, DISTANCE)
        with self.assertRaisesRegex(ValueError, "each soft constraint exactly once"):
            rank_completed_plans(handoff, [], soft_tiers=[["architecture"]])

    def test_unranked_preferences_join_the_weak_tier(self):
        handoff = handoff_for(ARCHITECTURE, DISTANCE, SEAFOOD)
        result = rank_completed_plans(handoff, [], soft_tiers=[["distance"]], weak_tier=["architecture"])
        self.assertEqual(result.soft_tiers, (("distance",), ("architecture", "seafood")))
        result = rank_completed_plans(handoff, [], soft_tiers=[["distance"]], weak_tier=[])
        self.assertEqual(result.soft_tiers, (("distance",), ("architecture", "seafood")))

    def test_repeated_preference_does_not_change_the_winner(self):
        duplicate = {**ARCHITECTURE, "id": "another_architecture_mention", "value": " Architecture "}
        handoff = handoff_for(ARCHITECTURE, DISTANCE, duplicate)
        plans = [
            CandidateFacts(candidate_id="A", total_cost_vnd=7_800_000, distance_km=65,
                           visit_types={"architecture"}),
            CandidateFacts(candidate_id="B", total_cost_vnd=7_600_000, distance_km=30,
                           visit_types=set()),
        ]
        self.assertEqual(rank_completed_plans(handoff, plans).winner, "B")
        self.assertEqual(rank_completed_plans(handoff, plans).soft_tiers, (("architecture", "distance"),))
        explicit = rank_completed_plans(handoff, plans, soft_tiers=[["architecture"]], weak_tier=["distance"])
        self.assertEqual(explicit.soft_tiers, (("architecture",), ("distance",)))
        with self.assertRaisesRegex(ValueError, "conflicting explicit tiers"):
            rank_completed_plans(handoff, plans, soft_tiers=[["architecture"], ["another_architecture_mention", "distance"]])

    def test_guard_survives_fusion_and_prevents_unconditional_ranking(self):
        condition = {"weather": "rain"}
        handoff = handoff_for({**ARCHITECTURE, "modality": "must", "guard": condition})
        candidate = next(c for c in handoff.constraint_candidates if c["constraint_id"] == "architecture")
        self.assertEqual(candidate["guard"], condition)
        self.assertIn("architecture", handoff.unresolved_references)
        with self.assertRaisesRegex(ValueError, "requires_clarification"):
            rank_completed_plans(handoff, [])

    def test_hotel_exception_requires_evidence_only_above_base_cap(self):
        query = ("The total budget must not exceed VND 8 million, "
                 "but we can go up to VND 9 million if the hotel is within 2 km of the city center.")
        parsed = read_group_trip_budget(query).confirmed_requirements()
        self.assertEqual(len(parsed), 1)
        handoff = handoff_for(*parsed, legacy_cap=False)
        self.assertEqual(handoff.readiness_status, "ready_with_pending_data_binding")
        plans = [
            CandidateFacts(candidate_id="base", total_cost_vnd=8_000_000),
            CandidateFacts(candidate_id="near", total_cost_vnd=8_700_000, hotel_center_distance_km=1),
            CandidateFacts(candidate_id="boundary", total_cost_vnd=9_000_000, hotel_center_distance_km=2),
            CandidateFacts(candidate_id="far", total_cost_vnd=8_700_000, hotel_center_distance_km="2.01"),
            CandidateFacts(candidate_id="unknown", total_cost_vnd=8_700_000),
            CandidateFacts(candidate_id="over", total_cost_vnd=9_000_001),
        ]
        result = rank_completed_plans(handoff, plans)
        self.assertEqual(set(result.scores), {"base", "near", "boundary"})
        self.assertEqual(result.rejected, {"far": ("hard:budget_cap",), "unknown": ("missing:budget_cap",),
                                           "over": ("hard:budget_cap",)})

    def test_conditional_cap_does_not_conflict_unconditionally_with_a_cost_floor(self):
        guard = {"kind": "hotel_center_budget_exception", "max_cost_vnd": 9_000_000, "max_center_distance_km": 2}
        cap = {**TARGET, "id": "conditional_cap", "value": 8_000_000, "modality": "must", "guard": guard}
        floor = {**TARGET, "id": "cost_floor", "value": 8_600_000, "modality": "must", "operator": "gte"}
        handoff = handoff_for(cap, floor, legacy_cap=False)
        result = rank_completed_plans(handoff, [
            CandidateFacts(candidate_id="A", total_cost_vnd=8_700_000, hotel_center_distance_km=2),
        ])
        self.assertEqual(result.winner, "A")

    def test_qualitative_hotel_proximity_and_invalid_exception_are_unresolved(self):
        for phrase in ("near the city center", "within walking distance of the city centre"):
            query = f"The total must not exceed VND 8 million, but it may go up to VND 9 million if the hotel is {phrase}."
            with self.assertRaisesRegex(ValueError, "Unverified budget clause"):
                read_group_trip_budget(query).confirmed_requirements()

        invalid = {**TARGET, "modality": "must", "guard": {
            "kind": "hotel_center_budget_exception", "max_cost_vnd": 7_000_000, "max_center_distance_km": 2,
        }}
        handoff = handoff_for(invalid, legacy_cap=False)
        self.assertEqual(handoff.readiness_status, "invalid_ir")
        self.assertIn("exception cap must exceed the base cap", handoff.validation_errors[0])

    def test_around_is_soft_and_an_explicit_cap_is_hard(self):
        plans = [CandidateFacts(candidate_id="A", total_cost_vnd=8_500_000)]
        soft = read_group_trip_budget("I'm thinking around VND 8 million.")
        hard = read_group_trip_budget("The total must not exceed 8,000,000 VND.")
        self.assertEqual(soft.confirmed_requirements()[0].modality, "prefer")
        self.assertEqual(hard.confirmed_requirements()[0].modality, "must")
        soft_result = rank_completed_plans(handoff_for(*soft.confirmed_requirements(), legacy_cap=False), plans)
        hard_result = rank_completed_plans(handoff_for(*hard.confirmed_requirements(), legacy_cap=False), plans)
        self.assertEqual(soft_result.scores, {"A": (1, 8_500_000)})
        self.assertIsNone(hard_result.winner)
        self.assertEqual(hard_result.rejected, {"A": ("hard:budget_cap",)})

    def test_english_budget_clauses_are_distinct_and_price_is_a_tiebreak_by_default(self):
        text = "The total cost cannot exceed VND 8.5 million. Ideally, I'd keep it within VND 7.5 million."
        parsed = read_group_trip_budget(text)
        handoff = handoff_for(*parsed.confirmed_requirements(), SEAFOOD, legacy_cap=False)
        self.assertEqual([c["constraint_id"] for c in handoff.constraint_candidates], ["budget_cap", "budget_target", "seafood"])
        self.assertEqual([r.value for r in parsed.constraints], [8_500_000, 7_500_000])
        plans = [
            CandidateFacts(candidate_id="A", total_cost_vnd=7_200_000, cuisines=set()),
            CandidateFacts(candidate_id="B", total_cost_vnd=7_400_000, cuisines={"seafood"}),
            CandidateFacts(candidate_id="C", total_cost_vnd=8_500_001, cuisines={"seafood"}),
        ]
        tiers = [["budget_target"], ["seafood"]]
        self.assertEqual(rank_completed_plans(handoff, plans, soft_tiers=tiers).winner, "B")
        self.assertEqual(rank_completed_plans(handoff, plans, soft_tiers=tiers, price_first=True).winner, "A")

    def test_budget_reader_keeps_strict_less_than(self):
        parsed = read_group_trip_budget("The total budget must be under VND 8 million.")
        handoff = handoff_for(*parsed.confirmed_requirements(), legacy_cap=False)
        result = rank_completed_plans(handoff, [CandidateFacts(candidate_id="A", total_cost_vnd=8_000_000)])
        self.assertIsNone(result.winner)

    def test_budget_reader_handles_coordinated_sentence_and_linked_target_mention(self):
        text = (
            "I'm visiting Hanoi for two days, and the total cost cannot exceed VND 9 million. "
            "Ideally, I'd keep it within VND 7.5 million. "
            "A seafood meal would be nice, but staying within VND 7.5 million matters more."
        )
        result = read_group_trip_budget(text)
        cap, target = result.confirmed_requirements()
        self.assertEqual([cap.value, target.value], [9_000_000, 7_500_000])
        self.assertEqual(len(target.evidence_references), 2)
        contradictory_reference = text.replace("but staying within VND 7.5", "but staying within VND 7.6")
        with self.assertRaisesRegex(ValueError, "Unverified budget clause"):
            read_group_trip_budget(contradictory_reference).confirmed_requirements()

    def test_unhandled_budget_wording_cannot_become_a_confirmed_hard_cap(self):
        for text in (
            "The total cost cannot exceed VND 8 million per person.",
            "The total cost cannot exceed VND 8 million unless we take a private driver.",
            "The total cost cannot exceed VND 8 million; unless we take a private driver.",
            "The total cost cannot exceed VND 8 million. Unless we take a private driver.",
            "I don't insist that the total cost cannot exceed VND 8 million.",
            "My budget is VND 8 million.",
            "The total cost cannot exceed USD 800.",
            "The total cost cannot exceed VND 8 million. The total cost cannot exceed VND 9 million.",
            "A seafood meal would be nice, but staying within VND 7.5 million matters more.",
        ):
            with self.subTest(text=text):
                result = read_group_trip_budget(text)
                self.assertTrue(result.unresolved_clauses)
                with self.assertRaisesRegex(ValueError, "Unverified budget clause"):
                    result.confirmed_requirements()
