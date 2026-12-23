"""`python -m roboframework.experiments` 진입점.

@doc: knowledge/semantic/design/Experiments.md#6-명령줄
"""

import sys

from .cli import main

# 실험을 돌리는 새 프로세스도 이 모듈을 가져오므로, 그때 명령을 다시 돌리지 않게 막는다.
if __name__ == "__main__":
    sys.exit(main())
