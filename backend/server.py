from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
import traceback
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from app.config import settings
from app.modules.itinerary_generator import ItineraryGenerator
from app.planning_service import (
    accept_final_plan,
    apply_choice,
    generate_tournament_options,
    plan_options,
    plan_trip,
    plan_trip_disc_fusion,
    smart_tournament,
    submit_partial_approval,
)
from app.services.llm import GeminiClient
from app.utils.logging import setup_logging
from app.utils.ssl import configure_ssl_certificates

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_DIR = PROJECT_ROOT / "frontend"


for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8")


class TravelPlanHandler(BaseHTTPRequestHandler):
    server_version = "TravelPlanHTTP/1.0"

    def do_GET(self) -> None:
        parsed_path = urlparse(self.path).path
        if parsed_path == "/api/key-status":
            self._send_json(_key_status())
            return
        if parsed_path == "/api/gemini-check":
            self._send_json(_gemini_check())
            return
        if parsed_path == "/api/cli-check":
            self._send_json(_cli_check())
            return
        if parsed_path == "/api/llm-check":
            self._send_json(_llm_check())
            return
        if parsed_path == "/api/survey":
            from app.modules.onboarding_survey import questions_payload

            self._send_json({"questions": questions_payload()})
            return
        if parsed_path == "/api/disc-questionnaire":
            from app.disc_fusion.core.questionnaire import public_questions

            self._send_json({"questions": public_questions()})
            return
        if parsed_path == "/api/disc-onboarding/quiz":
            from app.disc_fusion.core.questionnaire import load_onboarding_quiz

            self._send_json(load_onboarding_quiz())
            return
        if parsed_path == "/api/progress":
            from urllib.parse import parse_qs

            from app.planning_service import get_progress

            job = parse_qs(urlparse(self.path).query).get("job", [""])[0]
            self._send_json(get_progress(job))
            return
        if parsed_path == "/api/trip-session":
            from urllib.parse import parse_qs
            from app.disc_fusion.session import load_session

            args = parse_qs(urlparse(self.path).query)
            try:
                state = load_session(args["session_id"][0], int(args["user_id"][0]))
                self._send_json(state.model_dump(mode="json"))
            except (KeyError, IndexError, ValueError, FileNotFoundError) as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return
        self._serve_frontend(parsed_path)

    def do_POST(self) -> None:
        parsed_path = urlparse(self.path).path
        if parsed_path == "/api/key-status":
            self._handle_set_api_key()
            return
        if parsed_path == "/api/plan":
            self._handle_plan()
            return
        if parsed_path == "/api/astor-preview":
            if not settings.sandbox_mode:
                self._send_json({"error": "ASTOR preview requires PTS sandbox mode"}, status=HTTPStatus.FORBIDDEN)
                return
            try:
                from app.disc_fusion.astor_preview import AstorPreviewRequest, preview_astor_trip

                request = AstorPreviewRequest.model_validate(self._read_json())
                self._send_json(preview_astor_trip(request))
            except ValueError as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return
        if parsed_path == "/api/survey":
            self._handle_survey()
            return
        if parsed_path == "/api/disc-onboarding":
            try:
                from app.disc_fusion.integration import provision_disc_user

                payload = self._read_json()
                raw_identity = payload.get("user_id")
                if raw_identity is not None and (isinstance(raw_identity, bool)
                        or not isinstance(raw_identity, (int, str)) or not str(raw_identity).isdecimal()):
                    raise ValueError("invalid PTS user_id")
                identity = int(raw_identity) if raw_identity is not None else None
                if "onboarding" in payload:
                    result = provision_disc_user(submission_id=payload["submission_id"],
                        user_id=identity, v2_submission=payload["onboarding"])
                else:
                    version = payload.get("response_profile_version", "1.0")
                    if version not in {"1.0", "2.0"}:
                        raise ValueError("Unsupported onboarding response profile version")
                    result = provision_disc_user(payload["answers"], payload["preferences"],
                        submission_id=payload["submission_id"], user_id=identity)
                    if version == "1.0":
                        from app.disc_fusion.core.profile_contract import legacy_response_view
                        result = {**result, "profile": legacy_response_view(result["profile"])}
                self._send_json(result)
            except (KeyError, ValueError) as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return
        if parsed_path == "/api/plan-options":
            self._handle_plan_options()
            return
        if parsed_path == "/api/choose":
            self._handle_choose()
            return
        if parsed_path == "/api/tournament":
            self._handle_tournament()
            return
        if parsed_path == "/api/smart-select":
            self._handle_smart_select()
            return
        if parsed_path == "/api/partial-approval":
            self._handle_partial_approval()
            return
        if parsed_path == "/api/accept-plan":
            self._handle_accept_plan()
            return
        if parsed_path == "/api/trip-session/requirements":
            try:
                from app.disc_fusion.lifecycle import change_requirements
                payload = self._read_json()
                self._send_json(change_requirements(str(payload["session_id"]), int(payload["user_id"]),
                    int(payload["revision"]), list(payload["requirements"])))
            except (KeyError, ValueError, FileNotFoundError) as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return
        self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)

    def do_DELETE(self) -> None:
        parsed_path = urlparse(self.path).path
        if parsed_path == "/api/key-status":
            _clear_api_key()
            self._send_json(_key_status())
            return
        self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)

    def log_message(self, format: str, *args: Any) -> None:
        sys.stderr.write("%s - %s\n" % (self.address_string(), format % args))

    def _handle_set_api_key(self) -> None:
        try:
            payload = self._read_json()
            api_key = str(payload.get("api_key", "")).strip()
            if not api_key:
                self._send_json({"error": "Vui lòng nhập API key."}, status=HTTPStatus.BAD_REQUEST)
                return
            _set_api_key(api_key)
            self._send_json(_key_status())
        except Exception as exc:
            traceback.print_exc()
            self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_survey(self) -> None:
        try:
            payload = self._read_json()
            answers = payload.get("answers") or {}
            if not isinstance(answers, dict) or not answers:
                self._send_json({"error": "Thiếu đáp án khảo sát."}, status=HTTPStatus.BAD_REQUEST)
                return
            from app.modules.onboarding_survey import register_new_user

            result = register_new_user({str(k): str(v) for k, v in answers.items()})
            self._send_json(result)
        except Exception as exc:
            traceback.print_exc()
            self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_plan(self) -> None:
        try:
            payload = self._read_json()
            query = str(payload.get("query", "")).strip()
            if not query:
                self._send_json({"error": "Vui lòng nhập yêu cầu lập kế hoạch."}, status=HTTPStatus.BAD_REQUEST)
                return
            user_id = int(payload.get("user_id") or 1)
            top_k = int(payload.get("top_k") or settings.default_top_k)
            mode = str(payload.get("mode") or "legacy")
            if mode == "disc_fusion":
                result = plan_trip_disc_fusion(
                    query_text=query, user_id=user_id, top_k=top_k,
                    requirements=payload.get("requirements"),
                    excluded_categories=payload.get("excluded_categories"),
                    budget_scope=payload.get("budget_scope"),
                )
                self._send_json(result)
            elif mode == "legacy":
                result = plan_trip(query_text=query, user_id=user_id, top_k=top_k)
                self._send_json(_result_to_dict(result))
            else:
                self._send_json({"error": "Unsupported execution mode"}, status=HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            traceback.print_exc()
            self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_plan_options(self) -> None:
        try:
            payload = self._read_json()
            query = str(payload.get("query", "")).strip()
            if not query:
                self._send_json({"error": "Vui lòng nhập yêu cầu lập kế hoạch."}, status=HTTPStatus.BAD_REQUEST)
                return
            user_id = int(payload.get("user_id") or 1)
            top_k = int(payload.get("top_k") or settings.default_top_k)
            result = plan_options(query_text=query, user_id=user_id, top_k=top_k)
            self._send_json(_options_to_dict(result))
        except Exception as exc:
            traceback.print_exc()
            self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_choose(self) -> None:
        try:
            payload = self._read_json()
            query = str(payload.get("query", "")).strip()
            chosen = str(payload.get("chosen_label", "")).strip().upper()
            if not query:
                self._send_json({"error": "Thiếu query để tái dựng phương án."}, status=HTTPStatus.BAD_REQUEST)
                return
            if chosen not in {"A", "B"}:
                self._send_json({"error": "chosen_label phải là 'A' hoặc 'B'."}, status=HTTPStatus.BAD_REQUEST)
                return
            user_id = int(payload.get("user_id") or 1)
            top_k = int(payload.get("top_k") or settings.default_top_k)
            result = apply_choice(query_text=query, user_id=user_id, chosen_label=chosen, top_k=top_k)
            self._send_json(_choice_to_dict(result))
        except Exception as exc:
            traceback.print_exc()
            self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_tournament(self) -> None:
        try:
            payload = self._read_json()
            if payload.get("session_id"):
                from app.disc_fusion.lifecycle import tournament
                self._send_json(tournament(str(payload["session_id"]), int(payload["user_id"]),
                    int(payload["revision"]), selector=str(payload.get("selector") or "legacy")))
                return
            query = str(payload.get("query", "")).strip()
            if not query:
                self._send_json({"error": "Vui lòng nhập yêu cầu lập kế hoạch."}, status=HTTPStatus.BAD_REQUEST)
                return
            user_id = int(payload.get("user_id") or 1)
            top_k = int(payload.get("top_k") or settings.default_top_k)
            self._send_json(generate_tournament_options(query_text=query, user_id=user_id, top_k=top_k))
        except (ValueError, FileNotFoundError) as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.CONFLICT)
        except Exception as exc:
            traceback.print_exc()
            self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_smart_select(self) -> None:
        try:
            payload = self._read_json()
            query = str(payload.get("query", "")).strip()
            if not query:
                self._send_json({"error": "Vui lòng nhập yêu cầu lập kế hoạch."}, status=HTTPStatus.BAD_REQUEST)
                return
            user_id = int(payload.get("user_id") or 1)
            top_k = int(payload.get("top_k") or settings.default_top_k)
            job_id = str(payload.get("job_id") or "")
            self._send_json(smart_tournament(query_text=query, user_id=user_id, top_k=top_k, job_id=job_id or None))
        except Exception as exc:
            traceback.print_exc()
            self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_partial_approval(self) -> None:
        try:
            payload = self._read_json()
            if payload.get("session_id"):
                from app.disc_fusion.lifecycle import partial_approval
                self._send_json(partial_approval(str(payload["session_id"]), int(payload["user_id"]),
                    int(payload["revision"]), selected_label=payload.get("selected_label"),
                    approved=list(payload.get("approved") or []), rejected=list(payload.get("rejected") or []),
                    rejected_candidates=payload.get("rejected_candidates"),
                    strategy=str(payload.get("final_strategy") or "preference")))
                return
            query = str(payload.get("query", "")).strip()
            strategy = str(payload.get("final_strategy", "")).strip()
            if not query or not strategy:
                self._send_json({"error": "Thiếu query hoặc final_strategy."}, status=HTTPStatus.BAD_REQUEST)
                return
            user_id = int(payload.get("user_id") or 1)
            top_k = int(payload.get("top_k") or settings.default_top_k)
            result = submit_partial_approval(
                query_text=query,
                user_id=user_id,
                final_strategy=strategy,
                approved=list(payload.get("approved") or []),
                rejected=list(payload.get("rejected") or []),
                exclude=payload.get("exclude"),
                top_k=top_k,
            )
            self._send_json(result)
        except (ValueError, FileNotFoundError) as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.CONFLICT)
        except Exception as exc:
            traceback.print_exc()
            self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_accept_plan(self) -> None:
        try:
            payload = self._read_json()
            if payload.get("session_id"):
                from app.disc_fusion.lifecycle import finalize
                self._send_json(finalize(str(payload["session_id"]), int(payload["user_id"]),
                    int(payload["revision"]), strategy=str(payload.get("final_strategy") or "preference"),
                    learned_likes=list(payload.get("learned_likes") or []),
                    learned_dislikes=list(payload.get("learned_dislikes") or [])))
                return
            query = str(payload.get("query", "")).strip()
            strategy = str(payload.get("final_strategy", "")).strip()
            if not query or not strategy:
                self._send_json({"error": "Thiếu query hoặc final_strategy."}, status=HTTPStatus.BAD_REQUEST)
                return
            user_id = int(payload.get("user_id") or 1)
            top_k = int(payload.get("top_k") or settings.default_top_k)
            result = accept_final_plan(
                query_text=query,
                user_id=user_id,
                final_strategy=strategy,
                learned_likes=list(payload.get("learned_likes") or []),
                learned_dislikes=list(payload.get("learned_dislikes") or []),
                exclude=payload.get("exclude"),
                top_k=top_k,
            )
            self._send_json(result)
        except (ValueError, FileNotFoundError) as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.CONFLICT)
        except Exception as exc:
            traceback.print_exc()
            self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def _serve_frontend(self, path: str) -> None:
        relative = "index.html" if path in ("", "/") else unquote(path).lstrip("/")
        file_path = (FRONTEND_DIR / relative).resolve()
        try:
            file_path.relative_to(FRONTEND_DIR.resolve())
        except ValueError:
            self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)
            return
        if not file_path.exists() or not file_path.is_file():
            self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)
            return
        content_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
        body = file_path.read_bytes()
        self.send_response(HTTPStatus.OK)
        text_types = {"application/javascript", "application/json", "image/svg+xml"}
        header_content_type = f"{content_type}; charset=utf-8" if content_type.startswith("text/") or content_type in text_types else content_type
        self.send_header("Content-Type", header_content_type)
        self._send_no_store_headers()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw or "{}")

    def _send_json(self, payload: dict[str, Any], status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self._send_no_store_headers()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_no_store_headers(self) -> None:
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")


def _result_to_dict(result: Any) -> dict[str, Any]:
    return {
        "query": result.query.model_dump(),
        "profile": result.profile.model_dump(),
        "itinerary": result.itinerary.model_dump(),
        "rendered": result.rendered,
        "metrics": result.metrics,
        "candidate_counts": result.candidate_counts,
        "process_steps": result.process_steps,
        "failed_constraints": _failed_constraints(result.itinerary.constraints_passed),
    }


def _option_to_dict(option: Any) -> dict[str, Any]:
    return {
        "label": option.label,
        "title": option.title,
        "itinerary": option.itinerary.model_dump(),
        "rendered": option.rendered,
        "metrics": option.metrics,
        "total_cost": option.itinerary.total_cost,
        "failed_constraints": _failed_constraints(option.itinerary.constraints_passed),
    }


def _options_to_dict(result: Any) -> dict[str, Any]:
    return {
        "query": result.query.model_dump(),
        "profile": result.profile.model_dump(),
        "options": [_option_to_dict(option) for option in result.options],
        "comparison": result.comparison,
        "candidate_counts": result.candidate_counts,
        "process_steps": result.process_steps,
    }


def _choice_to_dict(result: Any) -> dict[str, Any]:
    return {
        "user_id": result.user_id,
        "chosen_label": result.chosen_label,
        "chosen_title": result.chosen_title,
        "rejected_label": result.rejected_label,
        "rejected_title": result.rejected_title,
        "rendered": result.rendered,
        "metrics": result.metrics,
        "learned": result.learned,
        "updated_preferences": result.updated_preferences,
    }


def _failed_constraints(constraints: dict[str, bool]) -> list[dict[str, str]]:
    return [
        {
            "name": name,
            "label": ItineraryGenerator.CONSTRAINT_LABELS.get(name, name),
            "reason": _constraint_reason(name),
        }
        for name, passed in constraints.items()
        if not passed
    ]


def _constraint_reason(name: str) -> str:
    reasons = {
        "budget": "Tổng chi phí vượt ngân sách yêu cầu.",
        "flight": "Không tìm được chuyến bay đúng tuyến hoặc chuyến bay được chọn chưa khớp origin/destination.",
        "room_type": "Không tìm được khách sạn đúng loại phòng yêu cầu.",
        "cuisine": "Không có hoặc không đủ nhà hàng đúng loại ẩm thực người dùng yêu cầu.",
        "time": "Tổng thời lượng tham quan trong một ngày vượt giới hạn thời gian.",
        "daily_attraction_count": "Số điểm tham quan trong một ngày vượt giới hạn cấu hình.",
        "meal_scheduling": "Chưa xếp đủ bữa sáng, trưa, tối cho mọi ngày.",
        "no_duplicate_poi": "Có điểm tham quan bị lặp trong lịch trình.",
        "opening_hours": "Có điểm tham quan thiếu hoặc sai định dạng giờ mở cửa.",
    }
    return reasons.get(name, "Ràng buộc này chưa thỏa mãn với tập ứng viên hiện có.")


def _key_status() -> dict[str, Any]:
    has_key = bool(os.getenv("GOOGLE_API_KEY") or settings.google_api_key)
    return {
        "has_google_api_key": has_key,
        "llm_provider": settings.llm_provider,
        "llm_model": settings.gemini_llm_model if settings.llm_provider == "gemini_api" else settings.llm_model,
        "llm_available": has_key if settings.llm_provider == "gemini_api" else settings.has_cli,
        "sandbox_mode": settings.sandbox_mode,
        "cli_cmd": settings.ai_cli_cmd,
        "cli_available": settings.has_cli,
        "cli_path": settings.cli_path,
        "use_live_flights": settings.use_live_flights,
        "currency": settings.currency,
        "usd_to_vnd": settings.usd_to_vnd,
        "embedding_model": settings.embedding_model,
        "ssl_cert_file": os.getenv("SSL_CERT_FILE"),
        "ssl_provider": os.getenv("TRAVEL_AI_SSL_PROVIDER"),
    }


def _cli_check() -> dict[str, Any]:
    from app.services.cli_llm import ClaudeCLIClient

    client = ClaudeCLIClient()
    text = client.invoke_text("Trả lời đúng một từ: OK")
    return {
        "ok": bool(text),
        "source": client.last_source,
        "cli_cmd": settings.ai_cli_cmd,
        "cli_path": settings.cli_path,
        "response_preview": (text or "")[:200],
        "error": client.last_error,
    }


def _llm_check() -> dict[str, Any]:
    client = GeminiClient()
    text = client.invoke_text("Trả lời đúng một từ: OK")
    return {
        "ok": bool(text),
        "provider": settings.llm_provider,
        "source": client.last_text_source,
        "response_preview": (text or "")[:200],
        "error": client.last_error,
    }


def _gemini_check() -> dict[str, Any]:
    # LLM đã chuyển sang CLI; endpoint này giờ kiểm tra riêng đường EMBEDDING (Gemini).
    client = GeminiClient()
    vector = client.embed_query("kiểm tra kết nối embedding")
    ok = bool(vector)
    return {
        "ok": ok,
        "source": client.last_embedding_query_source,
        "embedding_dim": len(vector) if vector else 0,
        "error": client.last_error,
        "ssl_provider": os.getenv("TRAVEL_AI_SSL_PROVIDER"),
        "ssl_cert_file": os.getenv("SSL_CERT_FILE"),
    }


def _set_api_key(api_key: str) -> None:
    os.environ["GOOGLE_API_KEY"] = api_key
    settings.google_api_key = api_key


def _clear_api_key() -> None:
    os.environ.pop("GOOGLE_API_KEY", None)
    settings.google_api_key = None


def run(host: str = "127.0.0.1", port: int = 8010) -> None:
    setup_logging()
    configure_ssl_certificates()
    server = ThreadingHTTPServer((host, port), TravelPlanHandler)
    print(f"Travel planning web UI: http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping server.")
    finally:
        server.server_close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the travel planning web UI.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8010)
    args = parser.parse_args()
    run(host=args.host, port=args.port)


if __name__ == "__main__":
    main()
