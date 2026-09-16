"""Deterministic QQMA recall benchmark for the versioned frozen 55-case corpus."""
from __future__ import annotations
import argparse, json, re
from pathlib import Path

def terms(text: str) -> set[str]:
    text = re.sub(r"[^\w\u3400-\u9fff]+", " ", text.lower())
    chars = [c for c in text if '\u3400' <= c <= '\u9fff']
    return set(text.split()) | set(chars) | {''.join(chars[i:i+2]) for i in range(len(chars)-1)}

def evaluate(cases: list[dict], *, top_k: int = 3) -> dict:
    rows=[]
    for case in cases:
        q=terms(case['query']); gid=str(case.get('group_id') or '')
        eligible=[d for d in case['documents'] if not gid or not d.get('group_id') or str(d.get('group_id')) == gid]
        ranked=sorted(eligible, key=lambda d: (len(q & terms(d['text'])) / max(1,len(q)), str(d['id'])), reverse=True)[:top_k]
        returned=[str(d['id']) for d in ranked]
        expected=set(map(str,case.get('expected_ids',[]))); negatives=set(map(str,case.get('negative_ids',[])))
        rows.append({'id':case['id'],'category':case['category'],'returned_ids':returned,'hit':bool(expected & set(returned)),'negative_leak':bool(negatives & set(returned)),'cross_group_leak':any(str(d.get('group_id') or '') != gid for d in ranked if gid and d.get('group_id'))})
    n=max(1,len(rows)); hits=sum(r['hit'] for r in rows); leaks=sum(r['negative_leak'] or r['cross_group_leak'] for r in rows)
    by={}
    for r in rows: by.setdefault(r['category'],[]).append(r)
    return {'case_count':len(rows),'hit_at_k':round(hits/n,4),'abstention_or_negative_safety':round(1-leaks/n,4),'negative_leaks':leaks,'by_category':{k:{'cases':len(v),'hit_at_k':round(sum(x['hit'] for x in v)/len(v),4),'negative_leaks':sum(x['negative_leak'] or x['cross_group_leak'] for x in v)} for k,v in sorted(by.items())},'cases':rows}

def main() -> int:
    p=argparse.ArgumentParser(); p.add_argument('--fixture',default=str(Path(__file__).parent / 'fixtures/qqma_memory_v2_recall_verification_55.json')); p.add_argument('--top-k',type=int,default=3); p.add_argument('--output'); a=p.parse_args()
    data=json.loads(Path(a.fixture).read_text(encoding='utf-8')); result=evaluate(data['cases'] if isinstance(data,dict) else data,top_k=a.top_k); result['fixture']=str(a.fixture); result['fixture_version']=data.get('version','') if isinstance(data,dict) else ''
    text=json.dumps(result,ensure_ascii=False,indent=2)+'\n'; print(text,end='');
    if a.output: Path(a.output).write_text(text,encoding='utf-8')
    return 0
if __name__=='__main__': raise SystemExit(main())
