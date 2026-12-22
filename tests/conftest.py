import pytest


@pytest.fixture(autouse=True)
def no_ambient_keys(monkeypatch):
    """测试不依赖开发者环境里的模型密钥，避免本机导出的变量改变结果。"""
    for name in ("NOVEL_API_KEY", "NOVEL_IMAGE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
