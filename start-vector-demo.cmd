@echo off
setlocal
cd /d "%~dp0"
set "SSU_VECTOR_PYTHON=.venv\Scripts\python.exe"
if not exist "%SSU_VECTOR_PYTHON%" (
    echo Set up Python and requirements as described in README.md first.
    pause
    exit /b 1
)
if not defined SSU_EMBEDDING_MODEL_PATH if exist "models\paraphrase-multilingual-MiniLM-L12-v2\config.json" set "SSU_EMBEDDING_MODEL_PATH=%CD%\models\paraphrase-multilingual-MiniLM-L12-v2"
if not defined SSU_GROUNDING_MODEL_PATH if exist "models\review-grounding-mdeberta-v3\config.json" set "SSU_GROUNDING_MODEL_PATH=%CD%\models\review-grounding-mdeberta-v3"
echo Local vector search demo with authored fictional reviews only.
echo Realistic fixture: 8 courses, 16 sections, 80 authored reviews.
echo Existing school server and private database are not changed.
echo Open http://localhost:8769/login.html and choose the demo button.
"%SSU_VECTOR_PYTHON%" scripts/serve_vector_demo.py
set "SSU_VECTOR_EXIT_CODE=%errorlevel%"
pause
exit /b %SSU_VECTOR_EXIT_CODE%
