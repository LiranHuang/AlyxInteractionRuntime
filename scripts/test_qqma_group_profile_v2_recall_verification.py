"""Regression: group L3 aggregates user-owned group facts and recalls them."""
import json, tempfile, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from qq_agent_service.app.qqma_memory_v2 import build_l3_user_profile as builder
from qq_agent_service.app.qqma_memory_v2 import recall_l3_user_profile as recall
from qq_agent_service.app.qqma_memory_v2.build_l2_memory import VECTOR_DIMENSIONS, connect_l2

def main():
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp); db=root/'l2.sqlite3'; out=root/'group_profile_v2'
        con=connect_l2(db)
        for i,(uid,text,scope,status) in enumerate([
            ('u1','群管理需要遵守禁言处理流程。','group','active'),
            ('u2','群里长期讨论铁血信条和战团。','group','active'),
            ('u3','私聊密码不应进入群画像。','private','active'),
            ('u4','已撤回的群规则。','group','deleted'),
        ]):
            con.execute('''INSERT INTO l2_items (id,content,subject_user_id,group_id,scope,confidence,source_type,source_ids_json,metadata_json,created_at,last_seen_at,quality_flags_json,embedding_json,source_hash,status) VALUES (?,?,?,?,?,.9,'test','["m"]','{}','2026-01-01','2026-01-01','[]',?, ?,?)''',(f'l2_{i}',text,uid,'g1',scope,json.dumps([0.0]*VECTOR_DIMENSIONS),f'h{i}',status))
        con.commit(); con.close()
        result=builder.build_l3_group_profiles(db_path=db,output_root=out,mode='deterministic_debug',group_id='g1',min_l2_items=1,refresh_kg=False)
        assert result['groups_built']==1, result
        profile=json.loads((out/'g1.json').read_text())
        assert set(profile['evidence']['subject_user_ids'])=={'u1','u2'}
        assert 'l2_0' in profile['evidence']['l2_item_ids'] and 'l2_1' in profile['evidence']['l2_item_ids']
        assert 'l2_2' not in profile['evidence']['l2_item_ids'] and 'l2_3' not in profile['evidence']['l2_item_ids']
        recall.embed_text=lambda text: [1.0]+[0.0]*(VECTOR_DIMENSIONS-1) # type: ignore
        items=recall.recall_l3_group_profile(group_id='g1',query='群管理禁言规则',profile_root=out,min_score=0.0)
        assert any('禁言' in item['text'] for item in items), items
        print(json.dumps({'ok':True,'groups_built':result['groups_built'],'recalled_ids':[i['id'] for i in items]},ensure_ascii=False))
if __name__=='__main__': main()
