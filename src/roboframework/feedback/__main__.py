"""`python -m roboframework.feedback run|healthcheck`: 피드백 서비스를 돌리거나 살아 있는지 본다.

@doc: knowledge/semantic/design/EngineFeedback.md#136-실행과-살아-있음
"""

import sys

from roboframework.feedback.cli import main

if __name__ == "__main__":
    sys.exit(main())
