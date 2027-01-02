"""데스크톱 화면이 부르는 엔진 API. FastAPI는 create_app을 부를 때 가져온다.

@doc: knowledge/semantic/design/EngineApi.md#5-패키지-구조
"""

from roboframework.api.settings import ApiSettings


def create_app(*args, **kwargs):  # type: ignore[no-untyped-def]
    """roboframework.api.app.create_app을 부른다(FastAPI를 그때 가져온다).

    @doc: knowledge/semantic/design/EngineApi.md#4-켜기
    """
    from roboframework.api.app import create_app as build

    return build(*args, **kwargs)


__all__ = ["ApiSettings", "create_app"]
