"""Embeddings through the same private, reserved OpenRouter boundary as chat."""
import logging
from types import SimpleNamespace

from openai import OpenAI, APIStatusError

from app.config import get_settings, Settings
from app.observability.langfuse import observe
from app.services import llm
from app.services.file_validation import MAX_EMBEDDED_CHARACTERS

logger = logging.getLogger(__name__)
settings = get_settings()
# Injection point for offline tests. Real clients are made with current settings.
client = None
EMBEDDING_MODEL = "openai/text-embedding-3-small"
EMBEDDING_DIMENSIONS = 1536
MAX_BATCH_SIZE = 100
EMBEDDING_PRICE_PER_MILLION = 0.02
MAX_EMBEDDING_INPUT_TOKENS = 2_000_000


@observe(name="embeddings.openai_3_small", as_type="generation", capture_input=False, capture_output=False)
def get_embeddings(texts: list[str]) -> list[list[float]]:
    from app.core import spend
    if not texts:
        return []
    valid = [text for text in texts if text and text.strip()]
    if not valid:
        return []
    item = spend.current()
    hosted = settings.is_hosted if isinstance(settings, Settings) else Settings.is_hosted.fget(settings)
    if hosted and (item is None or not settings.openrouter_api_key):
        raise spend.SpendStopped("A reservation and OpenRouter are required for embeddings")
    if sum(map(len, valid)) > MAX_EMBEDDED_CHARACTERS:
        raise spend.SpendStopped("Embedding input exceeds its character bound")
    bound = int(getattr(settings, "quiz_prompt_max_tokens", 50_000)) if item and item.feature == "quiz" else MAX_EMBEDDING_INPUT_TOKENS
    if sum(map(llm.token_bound, valid)) > bound:
        raise spend.SpendStopped("Embedding input exceeds its reserved bound")
    output = []
    for i in range(0, len(valid), MAX_BATCH_SIZE):
        batch = valid[i:i + MAX_BATCH_SIZE]
        maximum = sum(map(llm.token_bound, batch)) * getattr(settings, "openrouter_max_price_embedding", EMBEDDING_PRICE_PER_MILLION) / 1_000_000
        drawn = None
        charged = maximum
        try:
            endpoint = client if client is not None else OpenAI(
                api_key=settings.openrouter_api_key, base_url=llm.OPENROUTER_BASE_URL, max_retries=0, timeout=llm.request_timeout())
            drawn = llm.before_model_call(maximum)
            response = endpoint.embeddings.create(model=EMBEDDING_MODEL, input=batch,
                dimensions=EMBEDDING_DIMENSIONS,
                extra_body={"provider": llm.provider_rule(embedding=True)})
            usage = getattr(response, "usage", None)
            charged = llm.actual_cost(usage, maximum, embedding=True)
            records = sorted(response.data, key=lambda row: getattr(row, "index", 0))
            vectors = [row.embedding for row in records]
            if len(vectors) != len(batch) or any(len(vector) != EMBEDDING_DIMENSIONS for vector in vectors):
                raise ValueError("Embedding response has the wrong dimensions or count")
            output.extend(vectors)
            if usage is not None:
                llm._record_spend("OpenRouter", EMBEDDING_MODEL,
                    SimpleNamespace(prompt_tokens=getattr(usage, "prompt_tokens", 0), completion_tokens=0,
                                    cost=getattr(usage, "cost", None)), (getattr(settings, "openrouter_max_price_embedding", EMBEDDING_PRICE_PER_MILLION), 0))
        except llm.SpendCapReached:
            raise
        except APIStatusError as error:
            if 400 <= error.status_code < 500 and error.status_code != 408:  # a timeout may have been billed
                charged = 0
            logger.error("Embedding request refused (%s)", type(error).__name__)
            return []
        except Exception as error:
            logger.error("Embedding request failed (%s)", type(error).__name__)
            return []
        finally:
            if drawn is not None:
                llm.settle_call(drawn, charged, maximum)
    return output
