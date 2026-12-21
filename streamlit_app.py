"""Streamlit Community Cloud 진입 파일: 저장된 가상 예시만 보여 주는 읽기 전용 데모.

배포할 때 "Main file path"에 이 파일을 지정한다. Secrets나 환경 설정은 필요 없다.
로컬에서 미리 보려면: `uv run streamlit run streamlit_app.py`

- `DEMO_MODE`를 여기서 켠다. 설정을 빠뜨릴 수 없고, API 키가 있어도 외부 호출을 하지 않는다.
- 배포 환경은 작업 디렉터리가 저장소 루트이고 패키지(`src/jobbrief`)를 설치했다고 보장할 수 없어서
  `src`를 import 경로에 넣는다.
- `runpy`로 실행하는 이유: Streamlit은 상호작용마다 스크립트를 처음부터 다시 실행하는데, 그냥
  `import`하면 처음 한 번만 실행되기 때문이다.
"""

import os
import runpy
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
os.environ["DEMO_MODE"] = "true"

runpy.run_path(str(SRC / "jobbrief" / "ui" / "app.py"), run_name="__main__")
