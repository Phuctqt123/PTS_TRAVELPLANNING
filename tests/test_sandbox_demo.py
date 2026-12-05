from datetime import date

import pandas as pd

from app.config import settings
from app.disc_fusion.core.questionnaire import public_questions
from app.disc_fusion.integration import provision_disc_user
from app.planning_service import plan_trip_disc_fusion
from scripts.init_local_sandbox import initialize
from tests.test_translator import PDF_DEMO_PROMPT


def test_sandbox_store_runs_complete_disc_plan_without_touching_main_data(tmp_path, monkeypatch):
    sandbox = tmp_path / "sandbox"
    main_users = settings.project_root / "data" / "generated" / "users.csv"
    before = main_users.read_bytes()
    initialize(sandbox, today=date.today())
    assert len(pd.read_csv(sandbox / "flights.csv")) == 240
    assert pd.read_csv(sandbox / "users.csv").empty

    monkeypatch.setattr(settings, "generated_dir", sandbox)
    monkeypatch.setattr(settings, "sandbox_mode", True)
    monkeypatch.setattr(settings, "llm_provider", "gemini_api")
    monkeypatch.setattr(settings, "google_api_key", None)
    answers = {question["id"]: question["options"][0]["id"] for question in public_questions()}
    user = provision_disc_user(answers, {}, submission_id="sandbox-test")
    result = plan_trip_disc_fusion(PDF_DEMO_PROMPT, user["user_id"], top_k=15)

    assert result["downstream_execution"] == "completed"
    assert result["plan"]["candidate_counts"]["flights"] == 1
    assert result["plan"]["candidate_counts"]["return_flights"] == 1
    assert result["plan"]["itinerary"]["constraints_passed"]["budget"] is True
    assert result["plan"]["itinerary"]["constraints_passed"]["flight"] is True
    assert result["plan"]["itinerary"]["strategy"] == "cost_efficient"
    assert "SANDBOX SYNTHETIC" in result["plan"]["rendered"]

    initialize(sandbox, today=date.today())
    assert len(pd.read_csv(sandbox / "users.csv")) == 1
    assert main_users.read_bytes() == before
