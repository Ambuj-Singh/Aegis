from aegis.config import CODING_MODEL, FAST_MODEL, VISION_MODEL
from aegis.core.llm import ModelRouter


def test_model_routing() -> None:
    router = ModelRouter()
    assert router.choose_model("Tell me a joke") == FAST_MODEL
    assert router.choose_model("Fix this Python function") == CODING_MODEL
    assert router.choose_model("Describe this", has_image=True) == VISION_MODEL
