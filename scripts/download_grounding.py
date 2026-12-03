"""Pinned one-time public NLI download. No review upload or runtime downloading."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys
import uuid

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from backend.app.review_grounding import MODEL_NAME,UPSTREAM_REVISION,DEFAULT_DIRECTORY,FILES,model_digest


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--download',action='store_true')
    args=parser.parse_args()
    if not args.download: parser.error('Pass --download to prepare the ~580 MB public Korean-trained NLI model.')
    from huggingface_hub import HfApi,hf_hub_download
    import httpx
    info=HfApi().model_info(MODEL_NAME,revision=UPSTREAM_REVISION,token=False,files_metadata=True)
    files={f.rfilename:f for f in info.siblings if f.rfilename in FILES}
    if set(files)!=set(FILES): raise ValueError('missing required public files')
    size=sum(f.size or 0 for f in files.values())
    if size>650_000_000 or shutil.disk_usage(ROOT).free<size*2+100_000_000:
        raise ValueError('unexpected size or insufficient disk space')
    DEFAULT_DIRECTORY.mkdir(parents=True,exist_ok=True)
    for name,entry in files.items():
        path=DEFAULT_DIRECTORY/name
        if name!='model.safetensors':
            hf_hub_download(MODEL_NAME,name,revision=UPSTREAM_REVISION,token=False,local_dir=str(DEFAULT_DIRECTORY))
            continue
        expected=entry.lfs.sha256
        if path.is_file() and path.stat().st_size==entry.size:
            with path.open('rb') as stream: digest=hashlib.file_digest(stream,'sha256').hexdigest()
            if digest==expected: continue
        # A fresh URL avoids expired cached redirects on some networks.
        url=f'https://huggingface.co/{MODEL_NAME}/resolve/{UPSTREAM_REVISION}/{name}?download=true&nonce={uuid.uuid4().hex}'
        temporary=path.with_suffix('.safetensors.download')
        digest=hashlib.sha256();count=0;printed=0
        with httpx.stream('GET',url,follow_redirects=True,timeout=30) as response,temporary.open('wb') as stream:
            response.raise_for_status()
            for chunk in response.iter_bytes(1024*1024):
                count+=len(chunk)
                if count>entry.size: raise ValueError('oversized download')
                digest.update(chunk);stream.write(chunk)
                if count-printed>=64*1024*1024: print(f'Downloaded {count//1024//1024} MB',flush=True);printed=count
        if count!=entry.size or digest.hexdigest()!=expected: raise ValueError('weights fingerprint mismatch')
        temporary.replace(path)
    metadata={'model':MODEL_NAME,'upstreamRevision':UPSTREAM_REVISION,
              'sha256':model_digest(DEFAULT_DIRECTORY),'license':'MIT'}
    (DEFAULT_DIRECTORY/'model-fingerprint.json').write_text(json.dumps(metadata,indent=2),encoding='utf8')
    print(json.dumps({'ready':True,**metadata}),flush=True)
    return 0


if __name__=='__main__':
    try: raise SystemExit(main())
    except Exception as error:
        print('Grounding model preparation failed: '+type(error).__name__+'. Existing models/DB are preserved.',flush=True)
        raise SystemExit(1) from None
