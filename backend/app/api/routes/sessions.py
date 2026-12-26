"""Quiz session API routes.

NOTE (scale / event-loop, #18): these route handlers are intentionally plain
`def`, not `async def`. They call blocking sync I/O (Supabase, Qdrant, the LLM
via `session_manager`). FastAPI/Starlette runs sync handlers in a threadpool,
so that blocking work stays OFF the single event loop. Keep new handlers here
sync unless they are fully async (await-only) — adding `async` in front of a
handler that calls blocking `session_manager` functions re-freezes the loop.
"""

import logging

from fastapi import APIRouter, BackgroundTasks, HTTPException, Depends, Query
from uuid import UUID, uuid4

from app.config import get_settings
from app.models.quiz import (
    QuizSessionCreate,
    QuestionResponse,
    AnswerSubmit,
    AnswerResponse,
    AnswerResult,
    NextQuestionResponse,
    SessionStatus,
    SessionQuestionDetail,
)
from app.services.session_manager import (
    create_session,
    get_session,
    submit_answer,
    get_current_question,
    generate_next_question_bg,
    evaluate_answer_bg,
    wait_for_answer_verdict,
    wait_for_next_question,
    pick_review_document,
    start_drew_money,
    run_background_task,
)
from app.services.llm import SpendCapReached
from app.services.usage import (
    _get_today_str,
    consume_quiz_usage_or_429,
    enforce_review_limit_or_429,
    refund_quiz_usage,
)
from app.api.routes.documents import get_user_id_from_token
from app.core.supabase import supabase_admin
from app.core.rate_limit import rate_limiter, enforce_write_rate_limit
from app.core import limits

logger = logging.getLogger(__name__)

router = APIRouter()
settings = get_settings()


def enforce_quiz_rate_limit(user_id=Depends(get_user_id_from_token)):
    rate_limiter.check(
        key=f"quiz:{user_id}",
        requests_per_window=settings.quiz_requests_per_minute,
        window_seconds=60,
    )
    return user_id


@router.post("/", response_model=dict)
def create_quiz_session(
    request: QuizSessionCreate, user_id=Depends(enforce_write_rate_limit)
):
    """
    Create a new interactive quiz session.

    Args:
        request: The session creation request.
        user_id: The authenticated user's ID.

    Returns:
        Dictionary with session_id and first question.

    Raises:
        HTTPException: 404 if document not found, 400 if not ready, 429 over a
            daily limit, 500 on error.
        SpendCapReached: no model call is allowed; the app answers 503.
    """
    try:
        question_limit = limits.limit_value("questions_per_session", limits.plan_of(user_id))
        if request.num_questions > question_limit:
            raise HTTPException(400, detail=f"This plan allows at most {question_limit} questions per session.")
        if request.mode == "review":
            # Smart Review: auto-pick the most-due document and scope the
            # selector to its due concepts. It does not use up the quiz quota;
            # it has its own daily cap.
            day = _get_today_str()
            enforce_review_limit_or_429(user_id, day)
            session_id = str(uuid4())
            try:
                picked = pick_review_document(str(user_id))
                if not picked:
                    raise HTTPException(404, detail="No concepts are due for review right now.")
                review_document_id, due_ids = picked
                return create_session(
                    user_id=str(user_id), document_id=review_document_id,
                    num_questions=max(1, min(len(due_ids), question_limit)),
                    difficulty=request.difficulty, question_types=request.question_types,
                    session_type="review", session_id=session_id,
                )
            except Exception:
                if not start_drew_money(str(user_id), session_id):
                    limits.give_back(user_id, "review", day=day)
                raise

        if not request.document_id:
            raise HTTPException(status_code=400, detail="document_id is required.")

        # Verify document exists and belongs to user
        doc_response = (
            supabase_admin.table("documents")
            .select("*")
            .eq("id", request.document_id)
            .eq("user_id", str(user_id))
            .execute()
        )

        if not doc_response.data or len(doc_response.data) == 0:
            raise HTTPException(status_code=404, detail="Document not found")

        doc = doc_response.data[0]

        # Verify document is ready
        if doc["status"] != "ready":
            raise HTTPException(
                status_code=400,
                detail=f"Document is not ready for quiz. Current status: {doc['status']}",
            )

        if request.focus_concept_ids:
            if len(request.focus_concept_ids) > 3:
                raise HTTPException(
                    status_code=400, detail="Maximum 3 focus concepts allowed."
                )

            # Check for duplicates
            if len(set(request.focus_concept_ids)) != len(request.focus_concept_ids):
                raise HTTPException(
                    status_code=400, detail="Duplicate focus concept IDs requested."
                )

            # Validate UUID format
            try:
                for cid in request.focus_concept_ids:
                    UUID(cid)
            except ValueError:
                raise HTTPException(
                    status_code=400, detail="Invalid UUID format in focus_concept_ids."
                )

        # Count the quiz before creating it: question 1 costs model calls, so
        # a refused start must not get that far. A failed start is given back
        # to the day it was counted on.
        day = _get_today_str()
        counted = consume_quiz_usage_or_429(user_id, day)
        session_id = str(uuid4())
        try:
            return create_session(
                user_id=str(user_id),
                document_id=request.document_id,
                num_questions=request.num_questions,
                difficulty=request.difficulty,
                question_types=request.question_types,
                focus_concept_ids=request.focus_concept_ids, session_id=session_id,
            )
        except Exception:
            if counted and not start_drew_money(str(user_id), session_id):
                refund_quiz_usage(user_id, day)
            raise

    except (HTTPException, SpendCapReached):
        raise
    except Exception as e:
        logger.error("Failed to create quiz session for user %s (%s)", user_id, type(e).__name__)
        raise HTTPException(
            status_code=500, detail="Failed to create quiz session"
        )


@router.get("/{session_id}", response_model=SessionStatus)
def get_session_status(session_id: UUID, user_id=Depends(enforce_quiz_rate_limit)):
    """
    Get the status of a quiz session.

    Args:
        session_id: The session ID.
        user_id: The authenticated user's ID.

    Returns:
        SessionStatus with all questions and progress.

    Raises:
        HTTPException: 404 if session not found.
    """
    try:
        session = get_session(str(session_id), str(user_id))

        if not session:
            raise HTTPException(status_code=404, detail="Session not found")

        return SessionStatus(
            session_id=session["session_id"],
            document_id=session["document_id"],
            status=session["status"],
            difficulty=session["difficulty"],
            total_questions=session["total_questions"],
            answered_questions=session["answered_questions"],
            correct_answers=session["correct_answers"],
            score_percentage=session["score_percentage"],
            questions=[SessionQuestionDetail(**q) for q in session["questions"]],
            started_at=session["started_at"],
            completed_at=session["completed_at"],
        )

    except (HTTPException, SpendCapReached):
        raise
    except Exception as e:
        logger.error("Failed to get session %s status (%s)", session_id, type(e).__name__)
        raise HTTPException(
            status_code=500, detail="Failed to get session status"
        )


@router.get("/{session_id}/current", response_model=QuestionResponse)
def get_current_quiz_question(
    session_id: UUID, user_id=Depends(enforce_quiz_rate_limit)
):
    """
    Get the current (next unanswered) question in a session.

    Args:
        session_id: The session ID.
        user_id: The authenticated user's ID.

    Returns:
        QuestionResponse with the current question.

    Raises:
        HTTPException: 404 if session not found or complete, 410 if session not active.
    """
    try:
        # Verify session exists and belongs to user
        session_response = (
            supabase_admin.table("quiz_sessions")
            .select("*")
            .eq("id", str(session_id))
            .eq("user_id", str(user_id))
            .execute()
        )

        if not session_response.data:
            raise HTTPException(status_code=404, detail="Session not found")

        session = session_response.data[0]

        if session["status"] != "active":
            raise HTTPException(
                status_code=410,
                detail=f"Session is not active (status: {session['status']})",
            )

        question = get_current_question(str(session_id), str(user_id))

        if not question:
            raise HTTPException(
                status_code=404, detail="No more questions - quiz is complete"
            )

        return QuestionResponse(
            question_id=question["question_id"],
            question_number=question["question_number"],
            total_questions=question["total_questions"],
            question_type=question["question_type"],
            question_text=question["question_text"],
            options=question["options"],
            difficulty=question["difficulty"],
        )

    except (HTTPException, SpendCapReached):
        raise
    except Exception as e:
        logger.error("Failed to get session %s current question (%s)", session_id, type(e).__name__)
        raise HTTPException(
            status_code=500, detail="Failed to get current question"
        )


@router.post("/{session_id}/answer", response_model=AnswerResponse)
def submit_quiz_answer(
    session_id: UUID,
    question_id: UUID,
    answer_data: AnswerSubmit,
    background_tasks: BackgroundTasks,
    user_id=Depends(enforce_write_rate_limit),
):
    """Record an answer fast, then queue background work.

    MCQ / T-F are graded inline and we queue next-question generation. A
    `text_free` answer returns immediately with `eval_status="pending"`; we
    queue `evaluate_answer_bg`, which grades it off the request path and then
    triggers next-question generation itself. On pending, the frontend polls
    GET /answer for the verdict; otherwise it calls GET /next."""
    try:
        result = submit_answer(
            session_id=str(session_id),
            user_id=str(user_id),
            question_id=str(question_id),
            answer=answer_data.answer,
            input_method=answer_data.input_method,
        )

        eval_status = result.get("eval_status", "complete")
        if eval_status == "pending":
            # Grade off the request path; the eval task pre-warms the next
            # question once mastery is settled.
            background_tasks.add_task(
                run_background_task, evaluate_answer_bg, str(session_id), str(user_id), str(question_id)
            )
        elif not result["session_complete"]:
            # Schedule async generation of the next question — fire-and-forget.
            # The bg task is idempotent and short-circuits if the session ended.
            background_tasks.add_task(
                run_background_task, generate_next_question_bg, str(session_id), str(user_id)
            )

        return AnswerResponse(
            result=AnswerResult(
                is_correct=result["result"]["is_correct"],
                ungraded=result["result"].get("ungraded", False),
                # None on the pending fast path — the model answer is never
                # exposed before the async verdict lands.
                correct_answer=result["result"].get("correct_answer"),
                explanation=result["result"].get("explanation"),
                score_so_far=result["result"]["score_so_far"],
                total_answered=result["result"]["total_answered"],
                feedback=result["result"].get("feedback"),
                xp_awarded=result["result"].get("xp_awarded", 0),
                mastery_delta=result["result"].get("mastery_delta", 0.0),
            ),
            session_complete=result["session_complete"],
            session_ended_reason=result.get("session_ended_reason"),
            eval_status=eval_status,
        )

    except (HTTPException, SpendCapReached):
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error("Failed to submit session %s question %s answer (%s)", session_id, question_id, type(e).__name__)
        raise HTTPException(
            status_code=500, detail="Failed to submit answer"
        )


@router.get("/{session_id}/answer", response_model=AnswerResponse)
def get_answer_verdict(
    session_id: UUID,
    question_id: UUID,
    wait_ms: int = Query(default=5000, ge=0, le=10000),
    user_id=Depends(enforce_quiz_rate_limit),
):
    """Long-poll for the verdict of an async-graded `text_free` answer.

    Returns 200 with `eval_status="complete"` and the full result once
    background grading finishes, or `eval_status="pending"` (plus
    `retry_after_ms`) if grading has not finished within `wait_ms`. Pending
    responses carry only neutral fields — never `correct_answer` or
    `explanation`. 404 for an unknown session/question; 409 when the question
    has not been answered yet. MCQ / T-F answers are graded inline by
    POST /answer and never need this endpoint."""
    try:
        result = wait_for_answer_verdict(
            session_id=str(session_id),
            user_id=str(user_id),
            question_id=str(question_id),
            wait_ms=wait_ms,
        )
    except (HTTPException, SpendCapReached):
        raise
    except ValueError as e:
        detail = str(e)
        # "Session/Question not found" → 404; "Question not answered" → 409
        # (polling a verdict before submitting is a client-state conflict —
        # and must never return the model answer).
        status_code = 404 if "not found" in detail.lower() else 409
        raise HTTPException(status_code=status_code, detail=detail)
    except Exception as e:
        logger.error("Failed to fetch session %s answer verdict (%s)", session_id, type(e).__name__)
        raise HTTPException(status_code=500, detail="Failed to fetch answer verdict")

    r = result["result"]
    return AnswerResponse(
        result=AnswerResult(
            is_correct=r["is_correct"],
            ungraded=r.get("ungraded", False),
            correct_answer=r.get("correct_answer"),
            explanation=r.get("explanation"),
            score_so_far=r["score_so_far"],
            total_answered=r["total_answered"],
            feedback=r.get("feedback"),
            xp_awarded=r.get("xp_awarded", 0),
            mastery_delta=r.get("mastery_delta", 0.0),
            score=r.get("score"),
            hint=r.get("hint"),
            points_hit=r.get("points_hit"),
        ),
        session_complete=result["session_complete"],
        session_ended_reason=result.get("session_ended_reason"),
        eval_status=result["eval_status"],
        retry_after_ms=result.get("retry_after_ms"),
    )


@router.get("/{session_id}/next", response_model=NextQuestionResponse)
def get_next_question(
    session_id: UUID,
    wait_ms: int = Query(default=5000, ge=0, le=10000),
    user_id=Depends(enforce_quiz_rate_limit),
):
    """Long-poll for the next adaptive question.

    Returns 200 with one of:
      - {status: "ready", question: ...}
      - {status: "ended", reason: ..., summary: ...}
      - {status: "failed", error: ..., message: ...}
    or 200 with {status: "preparing", retry_after_ms: 500} if generation
    has not finished within `wait_ms`.
    """
    try:
        result = wait_for_next_question(
            session_id=str(session_id), user_id=str(user_id), wait_ms=wait_ms
        )
    except (HTTPException, SpendCapReached):
        raise
    except Exception as e:
        logger.error("Failed to fetch session %s next question (%s)", session_id, type(e).__name__)
        raise HTTPException(status_code=500, detail="Failed to fetch next question")

    status = result.get("status")
    question_payload = None
    q = result.get("question")
    if q:
        question_payload = QuestionResponse(
            question_id=q["question_id"],
            question_number=q["question_number"],
            total_questions=q["total_questions"],
            question_type=q["question_type"],
            question_text=q["question_text"],
            options=q.get("options"),
            difficulty=q["difficulty"],
        )

    return NextQuestionResponse(
        status=status,
        question=question_payload,
        retry_after_ms=result.get("retry_after_ms"),
        reason=result.get("reason"),
        summary=result.get("summary"),
        error=result.get("error"),
        message=result.get("message"),
    )
