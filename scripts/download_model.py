"""Explicit one-time public model download. Runtime analysis itself stays local."""
import argparse
from pathlib import Path
import sys
import hashlib
import json

root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root))
from backend.app.review_embeddings import MODEL_NAME, BASELINE_MODEL_NAME


if __name__=="__main__":
    parser=argparse.ArgumentParser(description="Optional SBERT model download; can consume substantial disk space.")
    parser.add_argument("--download",action="store_true",help="Explicitly enable the network download.")
    parser.add_argument("--model", choices=["minilm", "ko-sroberta"], default="minilm")
    args=parser.parse_args()
    if not args.download:parser.error("Pass --download only when you want to download the optional model.")
    try:
        from sentence_transformers import SentenceTransformer
        from huggingface_hub import HfApi, snapshot_download
    except ImportError:raise SystemExit("Install requirements-ml.txt in your virtual environment first.")
    selected_model = MODEL_NAME if args.model == "minilm" else BASELINE_MODEL_NAME
    destination=root/"models"/selected_model.split("/")[-1]
    revision = HfApi().model_info(selected_model, token=False).sha
    snapshot_download(selected_model, revision=revision, local_dir=str(destination), token=False,
                      allow_patterns=["*.json", "*.txt", "*.safetensors", "*.model", "1_Pooling/*"])
    model=SentenceTransformer(str(destination),device="cpu",trust_remote_code=False,
                              local_files_only=True,
                              model_kwargs={"use_safetensors":True})
    model.save_pretrained(str(destination))
    digest = hashlib.sha256()
    for file in sorted(destination.rglob("*")):
        if file.is_file() and file.name != "model-fingerprint.json" and ".cache" not in file.parts:
            digest.update(file.relative_to(destination).as_posix().encode())
            with file.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
    (destination / "model-fingerprint.json").write_text(json.dumps({"model": selected_model, "upstreamRevision": revision, "sha256": digest.hexdigest()}, indent=2), encoding="utf-8")
    print("Downloaded optional public model to:",destination)
    print("Set SSU_EMBEDDING_MODEL_PATH to that directory, then restart the local server.")
