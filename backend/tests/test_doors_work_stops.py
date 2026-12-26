"""Budget/account stops cross every fallback boundary without another paid call."""
import ast
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

from fastapi import HTTPException
import pytest

from app.core.spend import SpendStopped
from app.services import quiz_generator as quiz, answer_evaluator as grader, concepts, retrieval
from app.services.work_stops import propagate_stop


@pytest.fixture(params=['budget','deleted'])
def stop(request):
    return SpendStopped('stopped') if request.param == 'budget' else HTTPException(401, detail='Invalid or expired token')


def throws(error):
    return Mock(side_effect=error)


def same_stop(error, operation):
    with pytest.raises(type(error)) as caught:
        operation()
    assert caught.value is error


def test_writer_never_uses_second_model_after_stop(monkeypatch, stop):
    fallback = Mock()
    monkeypatch.setattr(quiz,'call_kimi',throws(stop))
    monkeypatch.setattr(quiz,'call_openai',fallback)
    same_stop(stop, lambda: quiz._call_quiz_llm('system','material'))
    fallback.assert_not_called()


def test_solver_never_accepts_question_after_stop(monkeypatch, stop):
    quote = 'This source passage contains enough characters to support the question.'
    q = {'question_type':'text_tf','question_text':'A statement','correct_answer':'true','source_quote':quote}
    monkeypatch.setattr(quiz,'call_kimi',throws(stop))
    same_stop(stop, lambda: quiz._verification_failure(q,[{'content':quote}],True))


def test_writer_outer_handler_never_generates_after_retrieval_stop(monkeypatch, stop):
    model = Mock()
    monkeypatch.setattr(quiz,'retrieve_for_concept',throws(stop))
    monkeypatch.setattr(quiz,'_call_quiz_llm',model)
    same_stop(stop, lambda: quiz.generate_quiz_questions('d',target_concepts=[{'name':'Cells'}],focus_concept_ids=['c'],user_id='u'))
    model.assert_not_called()


def test_neighbour_lookup_does_not_hide_account_or_spend_stop(monkeypatch, stop):
    db = MagicMock()
    db.table.return_value.select.return_value.eq.return_value.execute.side_effect = stop
    monkeypatch.setattr(quiz,'supabase_admin',db)
    same_stop(stop, lambda: quiz._distractor_concepts('d','c'))


def test_dedup_stop_does_not_deliver_or_retry(monkeypatch, stop):
    from app.services import session_manager
    generate = Mock(return_value=[{'question_text':'One question'}])
    monkeypatch.setattr(quiz,'generate_quiz_questions',generate)
    monkeypatch.setattr(session_manager,'_semantic_duplicate_check',throws(stop))
    same_stop(stop, lambda: quiz.generate_single_question('d',{'id':'c'},session_id='s',user_id='u'))
    generate.assert_called_once()


def test_grading_passages_never_fall_back_to_no_sources(monkeypatch, stop):
    monkeypatch.setattr(grader,'retrieve_relevant_chunks',throws(stop))
    model = Mock()
    monkeypatch.setattr(grader,'call_kimi',model)
    same_stop(stop, lambda: grader.evaluate_free_text('answer','reference','question',document_id='d',user_id='u'))
    model.assert_not_called()


def test_grader_never_uses_other_provider_or_default_grade_after_stop(monkeypatch, stop):
    monkeypatch.setattr(grader,'call_kimi',throws(stop))
    fallback = Mock()
    monkeypatch.setattr(grader,'call_openai',fallback)
    same_stop(stop, lambda: grader.evaluate_free_text('answer','reference','question'))
    fallback.assert_not_called()


def test_concept_writer_stop_prevents_title_call(monkeypatch, stop):
    model = throws(stop)
    title = Mock()
    db = MagicMock()
    db.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = []
    monkeypatch.setattr(concepts,'supabase_admin',db)
    monkeypatch.setattr(concepts,'call_kimi',model)
    monkeypatch.setattr(concepts,'generate_ai_title',title)
    same_stop(stop, lambda: concepts.extract_concepts('d',[{'chunk_index':0,'content':'Cells are a foundation of life.'}]))
    model.assert_called_once()
    title.assert_not_called()


def test_title_model_stop_crosses_inner_and_outer_handlers(monkeypatch, stop):
    db = MagicMock()
    db.table.return_value.select.return_value.eq.return_value.single.return_value.execute.return_value.data = {}
    model = throws(stop)
    monkeypatch.setattr(concepts,'supabase_admin',db)
    monkeypatch.setattr(concepts,'call_kimi',model)
    same_stop(stop, lambda: concepts.generate_ai_title('d',[],[{'content':'lesson'}]))
    model.assert_called_once()
    db.table.return_value.update.assert_not_called()


def test_title_lookup_stop_never_calls_model(monkeypatch, stop):
    db = MagicMock()
    db.table.return_value.select.return_value.eq.return_value.single.return_value.execute.side_effect = stop
    model = Mock()
    monkeypatch.setattr(concepts,'supabase_admin',db)
    monkeypatch.setattr(concepts,'call_kimi',model)
    same_stop(stop, lambda: concepts.generate_ai_title('d',[],[]))
    model.assert_not_called()


@pytest.mark.parametrize('path',['dense','simple','hybrid'])
def test_each_retrieval_fallback_preserves_stop(monkeypatch, stop, path):
    monkeypatch.setattr(retrieval,'_owned_document',lambda *_a: None)
    search = Mock()
    monkeypatch.setattr(retrieval,'search_vectors',search)
    if path == 'hybrid':
        monkeypatch.setattr(retrieval,'_document_index',throws(stop))
        fallback = Mock()
        monkeypatch.setattr(retrieval,'retrieve_relevant_chunks',fallback)
        same_stop(stop, lambda: retrieval.retrieve_for_concept('d',{},user_id='u'))
        fallback.assert_not_called()
    else:
        monkeypatch.setattr(retrieval,'get_embeddings',throws(stop))
        if path == 'dense':
            same_stop(stop, lambda: retrieval._dense_ranking('query','d',1,'u'))
        else:
            same_stop(stop, lambda: retrieval.retrieve_relevant_chunks('query','d',user_id='u'))
    search.assert_not_called()


def test_each_broad_model_handler_has_stop_guard():
    # Structural gate complements the behavioral tests: a newly added catch
    # cannot silently become a fresh paid fallback around the central guard.
    root = Path(__file__).resolve().parents[1] / 'app/services'
    sites = []
    for filename in ('quiz_generator.py','answer_evaluator.py','concepts.py','retrieval.py'):
        tree = ast.parse((root/filename).read_text())
        for handler in (n for n in ast.walk(tree) if isinstance(n,ast.ExceptHandler)):
            if isinstance(handler.type,ast.Name) and handler.type.id == 'Exception':
                first = handler.body[0]
                assert isinstance(first,ast.Expr) and isinstance(first.value,ast.Call)
                assert isinstance(first.value.func,ast.Name) and first.value.func.id == 'propagate_stop', (filename,handler.lineno)
                sites.append((filename,handler.lineno))
    assert len(sites) >= 15
