"""独立解释器入口。只读取父进程在临时目录提供的文件。"""
import json
from pathlib import Path
import sys


def paddle(count):
    import cv2
    from paddleocr import TextRecognition
    path = Path(sys.prefix) / "models/PP-OCRv5_mobile_rec_infer"
    if not path.is_dir():
        raise FileNotFoundError("missing local weights")
    model = TextRecognition(model_name="PP-OCRv5_mobile_rec", model_dir=str(path),
                            device="cpu", cpu_threads=1, enable_mkldnn=False)
    results = []
    for i in range(0,count,16):
        batch = [cv2.imread(f"{j}.png") for j in range(i,min(i+16,count))]
        preds = list(model.predict(input=batch, batch_size=8))
        if len(preds) != len(batch):
            raise ValueError("unaligned predictions")
        results.extend((p["rec_text"],float(p["rec_score"])) for p in preds)
    return results


def flatten(obj):
    if isinstance(obj, str):
        return obj
    if isinstance(obj, list):
        return "".join(flatten(item) for item in obj)
    return flatten(getattr(obj,"content",""))


def mineru(count):
    from mineru.backend.analyze import doc_analyze
    doc,_ = doc_analyze(Path("source.pdf").read_bytes(), effort="flash", image_analysis=False)
    return [dict(page=p.page_idx+1, bbox=b.bbox, bbox_space="normalized_page", text=flatten(b)[:1500], engine="MinerU-flash")
            for p in doc.pages[:count] for b in p.blocks if flatten(b).strip()][:500]


if __name__ == "__main__":
    data = {"mineru":mineru,"paddle":paddle}[sys.argv[1]](int(sys.argv[2]))
    Path("result.json").write_text(json.dumps(data,ensure_ascii=False,allow_nan=False),encoding="utf-8")
