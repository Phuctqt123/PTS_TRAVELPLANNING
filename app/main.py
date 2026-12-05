from __future__ import annotations

import sys

import typer
from rich.console import Console
from rich.panel import Panel

from app.config import settings
from app.modules.dataset_generator import generate_dataset
from app.planning_service import (
    accept_final_plan,
    apply_choice,
    generate_tournament_options,
    plan_options,
    plan_trip,
    plan_trip_disc_fusion,
    submit_partial_approval,
)
from app.planning_service import CATEGORIES, CATEGORY_LABELS
from app.utils.logging import setup_logging
from app.utils.money import format_vnd

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8")

app = typer.Typer(help="CLI lap ke hoach du lich AI theo kien truc Personal Travel Solver.")
console = Console()


@app.command()
def generate(small: bool = typer.Option(False, help="Tao bo du lieu demo nho.")) -> None:
    setup_logging()
    sizes = dict(users=40, attractions=180, restaurants=100, hotels=60, flights=220, reviews=600) if small else {}
    paths = generate_dataset(**sizes)
    console.print(paths)


@app.command()
def plan(
    query: str = typer.Option(..., "--query", "-q", prompt="Truy van du lich"),
    user_id: int = typer.Option(1, "--user-id", "-u", prompt="Ma nguoi dung"),
    top_k: int = typer.Option(settings.default_top_k, help="So diem tham quan sau rerank dua vao solver."),
    mode: str = typer.Option("legacy", help="legacy or disc_fusion"),
    budget_scope: str | None = typer.Option(None, help="Explicit budget scope: per_group or per_person"),
) -> None:
    setup_logging()
    if mode == "disc_fusion":
        result = plan_trip_disc_fusion(query_text=query, user_id=user_id, top_k=top_k,
                                       budget_scope=budget_scope)
        if result["downstream_execution"] == "completed":
            console.print(Panel(result["plan"]["rendered"], title="DISC-Fusion PTS"))
        else:
            console.print({"status": result["status"], "handoff": result.get("handoff"),
                           "compatibility": result.get("compatibility")})
        return
    if mode != "legacy":
        raise typer.BadParameter("mode must be legacy or disc_fusion")
    result = plan_trip(query_text=query, user_id=user_id, top_k=top_k)
    console.print(Panel(result.rendered, title="Bo giai du lich ca nhan hoa"))
    console.print({"ho_so_nguoi_dung": result.profile.model_dump(), "chi_so_danh_gia": result.metrics})


@app.command()
def learn(
    query: str = typer.Option(..., "--query", "-q", prompt="Truy van du lich"),
    user_id: int = typer.Option(1, "--user-id", "-u", prompt="Ma nguoi dung"),
    top_k: int = typer.Option(settings.default_top_k, help="So diem tham quan sau rerank dua vao solver."),
    choice: str = typer.Option(None, "--choice", "-c", help="Chon truoc 'A' hoac 'B' de chay khong tuong tac."),
) -> None:
    """Tao 2 phuong an, nguoi dung chon 1, he thong hoc so thich va ghi vao users.csv."""
    setup_logging()
    options_result = plan_options(query_text=query, user_id=user_id, top_k=top_k)
    comparison = options_result.comparison
    for option in options_result.options:
        console.print(
            Panel(
                option.rendered,
                title=f"Phuong an {option.label} - {option.title} ({format_vnd(option.itinerary.total_cost)})",
            )
        )
    console.print({"ai_so_sanh": comparison})

    selected = (choice or "").strip().upper()
    while selected not in {"A", "B"}:
        selected = typer.prompt("Ban chon phuong an nao? (A/B)").strip().upper()

    result = apply_choice(query_text=query, user_id=user_id, chosen_label=selected, top_k=top_k)
    console.print(
        Panel(
            result.rendered,
            title=f"Da chon phuong an {result.chosen_label} - {result.chosen_title}",
        )
    )
    console.print(
        {
            "tu_khoa_da_hoc": result.learned,
            "so_thich_sau_cap_nhat": result.updated_preferences,
        }
    )


@app.command()
def tournament(
    query: str = typer.Option(..., "--query", "-q", prompt="Truy van du lich"),
    user_id: int = typer.Option(1, "--user-id", "-u", prompt="Ma nguoi dung"),
    top_k: int = typer.Option(settings.default_top_k, help="So diem tham quan sau rerank."),
    auto: bool = typer.Option(False, "--auto", help="Tu dong chon winner (preference cao nhat) va duyet tat ca."),
) -> None:
    """W2 nang cap: Tournament 4 phuong an -> duyet tung phan -> sua -> chot va luu."""
    setup_logging()
    data = generate_tournament_options(query_text=query, user_id=user_id, top_k=top_k)
    options = data["options"]
    for opt in options:
        s = opt["summary"]
        console.print(
            Panel(
                opt["rendered"],
                title=(
                    f"{opt['label']} - {opt['title']} | {format_vnd(s['total_cost'])} | "
                    f"{s['total_travel_distance_km']:.0f}km | +++ {', '.join(opt['pros']) or '-'} | --- {', '.join(opt['cons']) or '-'}"
                ),
            )
        )

    # Tournament bracket k=2: winner dau gap lan luot cac plan con lai.
    labels = [o["label"] for o in options]
    winner = labels[0]
    for opponent in labels[1:]:
        if auto:
            wp = next(o for o in options if o["label"] == winner)
            op = next(o for o in options if o["label"] == opponent)
            winner = winner if wp["summary"]["preference_match"] >= op["summary"]["preference_match"] else opponent
        else:
            choice = typer.prompt(f"Vong dau: chon {winner} hay {opponent}? ({winner}/{opponent})").strip().upper()
            winner = choice if choice in (winner, opponent) else winner
    final = next(o for o in options if o["label"] == winner)
    final_strategy = final["strategy"]
    console.print(f"[bold]Winner: {winner} - {final['title']}[/bold]")

    # Partial approval (+ repair loop).
    likes: list[str] = []
    dislikes: list[str] = []
    exclude: dict = {}
    plan = final
    for round_no in range(3):
        if auto:
            approved, rejected = list(CATEGORIES), []
        else:
            approved, rejected = [], []
            for cat in CATEGORIES:
                ok = typer.prompt(f"Duyet {CATEGORY_LABELS[cat]}? (y/n)").strip().lower()
                (approved if ok != "n" else rejected).append(cat)
        result = submit_partial_approval(
            query_text=query, user_id=user_id, final_strategy=final_strategy,
            approved=approved, rejected=rejected, exclude=exclude, top_k=top_k,
        )
        for t in result["learned"].get("new_likes", []):
            if t not in likes:
                likes.append(t)
        for t in result["learned"].get("new_dislikes", []):
            if t not in dislikes:
                dislikes.append(t)
        exclude = result["exclude"]
        if result["ready"]:
            break
        plan = result["repaired_plan"]
        console.print(Panel(plan["rendered"], title=f"Plan da sua (vong {round_no + 1})"))

    accepted = accept_final_plan(
        query_text=query, user_id=user_id, final_strategy=final_strategy,
        learned_likes=likes, learned_dislikes=dislikes, exclude=exclude, top_k=top_k,
    )
    console.print(Panel(accepted["rendered"], title="FINAL PLAN da chot"))
    console.print(
        {
            "tu_khoa_da_hoc": {"likes": likes, "dislikes": dislikes},
            "so_thich_sau_cap_nhat": accepted["updated_preferences"],
            "chi_so": accepted["summary"],
        }
    )


@app.command()
def demo() -> None:
    plan(
        query="Lap ke hoach du lich 4 ngay tu TP Ho Chi Minh den Da Nang duoi 1200 USD. Toi thich dia diem lich su va hai san.",
        user_id=1,
        top_k=settings.default_top_k,
    )


if __name__ == "__main__":
    app()
