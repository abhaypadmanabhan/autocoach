import json
import logging
from types import SimpleNamespace
from unittest.mock import Mock,MagicMock
import pytest
from app.services import concepts,quiz_generator as quiz,answer_evaluator as grader
from app.observability import langfuse as obs
from app.config import Settings

MARKER='DOORS_PRIVATE_DOCUMENT_AND_ANSWER'


@pytest.mark.parametrize('path',['generation','concept_parse','concept_insert','title','grading'])
def test_r7_production_logs_never_include_private_material(monkeypatch,caplog,path):
    monkeypatch.setattr(obs,'get_settings',lambda: Settings.model_construct(environment='production'))
    db=MagicMock()
    db.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data=[]
    db.table.return_value.select.return_value.eq.return_value.single.return_value.execute.return_value.data={}
    monkeypatch.setattr(concepts,'supabase_admin',db)
    with caplog.at_level(logging.DEBUG):
        if path=='generation':
            monkeypatch.setattr(quiz,'retrieve_relevant_chunks',lambda **_kw: [{'content':MARKER,'chunk_index':0}])
            monkeypatch.setattr(quiz,'_call_quiz_llm',lambda *_a: json.dumps({'questions':[{'question_type':'unsupported','question_text':MARKER,'correct_answer':MARKER}]}))
            quiz.generate_quiz_questions('d',user_id='u')
        elif path=='concept_parse':
            monkeypatch.setattr(concepts,'call_kimi',lambda *_a,**_kw: json.dumps({'concepts':[{'concept_name':MARKER}]}))
            concepts.extract_concepts('d',[{'content':MARKER,'chunk_index':0}])
        elif path=='concept_insert':
            payload={'concepts':[{'concept_name':MARKER,'concept_description':MARKER,'importance_score':5,'prerequisites':[]}]}
            monkeypatch.setattr(concepts,'call_kimi',lambda *_a,**_kw: json.dumps(payload))
            db.table.return_value.insert.return_value.execute.side_effect=RuntimeError(MARKER)
            concepts.extract_concepts('d',[{'content':MARKER,'chunk_index':0}])
        elif path=='title':
            monkeypatch.setattr(concepts,'call_kimi',lambda *_a,**_kw: MARKER)
            concepts.generate_ai_title('d',[],[{'content':MARKER}])
        else:
            monkeypatch.setattr(grader,'call_kimi',Mock(side_effect=RuntimeError(MARKER)))
            grader.evaluate_free_text(MARKER,MARKER,MARKER)
    assert all(MARKER not in record.getMessage() for record in caplog.records)
