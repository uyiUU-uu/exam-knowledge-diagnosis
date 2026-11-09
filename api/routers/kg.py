"""
知识图谱路由：/api/kg、/api/chapters、/api/kp/{kp_id}
以及动态编辑接口：/api/kg/nodes*、/api/kg/edges*
"""
from typing import Optional, List
from fastapi import APIRouter, HTTPException, Body, Path, Request
from pydantic import BaseModel
from api.security import require_admin
import copy
from api.routers.training import _start_rebuild_job

router = APIRouter(prefix="/api", tags=["Knowledge Graph"])


# 请求体模型
class KGNodeCreate(BaseModel):
    name: str
    chapter: str = "新增章节"
    difficulty: float = 0.5
    prerequisites: List[int] = []


class KGEdgeCreate(BaseModel):
    pre_id: int
    post_id: int


@router.get("/kg")
def get_knowledge_graph(request: Request):
    """获取知识图谱数据（前端可视化用）"""
    kg = request.app.state.kg
    return kg.to_dict()


@router.get("/chapters")
def get_chapters(request: Request):
    """获取所有章节"""
    kg = request.app.state.kg
    chapters = []
    for ch in kg.get_all_chapters():
        kps = kg.get_kp_by_chapter(ch)
        chapters.append({
            "name": ch,
            "kp_count": len(kps),
            "kp_ids": kps,
            "kp_names": [kg.get_kp_name(k) for k in kps]
        })
    return chapters


@router.get("/kp/{kp_id}")
def get_kp_detail(kp_id: int = Path(...), request: Request = None):
    """获取知识点详情（含前置/后继/所属章节）"""
    kg = request.app.state.kg
    if kp_id not in kg.nodes:
        raise HTTPException(status_code=404, detail=f"知识点 {kp_id} 不存在")
    kp = kg.nodes[kp_id]
    # 后继知识点：其他节点将其列为前置
    descendants = [nid for nid, node in kg.nodes.items()
                   if kp_id in node.prerequisites]
    return {
        "kp_id": kp.id,
        "kp_name": kp.name,
        "chapter": kp.chapter,
        "difficulty": kp.difficulty,
        "description": kp.description,
        "prerequisites": [{
            "kp_id": p,
            "kp_name": kg.get_kp_name(p),
        } for p in kp.prerequisites],
        "descendants": [{
            "kp_id": d,
            "kp_name": kg.get_kp_name(d),
        } for d in sorted(descendants)],
    }


# ==================== 知识图谱动态编辑接口 ====================

@router.post("/kg/nodes")
def add_kg_node(payload: KGNodeCreate, request: Request):
    require_admin(request)
    """动态新增知识点（自动触发后台模型重建）"""
    original = request.app.state.kg
    kg = copy.deepcopy(original)

    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="知识点名称不能为空")
    chapter = (payload.chapter or "新增章节").strip() or "新增章节"
    difficulty = max(0.0, min(1.0, payload.difficulty))
    prereqs = list(dict.fromkeys(payload.prerequisites))

    for p in prereqs:
        if p not in kg.nodes:
            raise HTTPException(status_code=400, detail=f"前置知识点 {p} 不存在")
    if any(p == kg.next_id() for p in prereqs):
        raise HTTPException(status_code=400, detail="前置知识点不能是自身")

    new_id = kg.next_id()
    from knowledge_graph.kg_builder import KnowledgePoint
    kg.add_node(KnowledgePoint(
        id=new_id, name=name, chapter=chapter,
        difficulty=difficulty, prerequisites=prereqs))
    kg._build_adjacency_matrix()

    job_id = _start_rebuild_job(request, f"新增知识点「{name}」", kg, base_kg=original)
    return {
        "kp_id": new_id,
        "job_id": job_id,
        "message": f"已提交新增知识点「{name}」(ID={new_id})，后台重建模型中",
    }


@router.delete("/kg/nodes/{kp_id}")
def delete_kg_node(kp_id: int = Path(...), request: Request = None):
    require_admin(request)
    """动态删除知识点（自动触发后台模型重建）"""
    original = request.app.state.kg
    kg = copy.deepcopy(original)
    if kp_id not in kg.nodes:
        raise HTTPException(status_code=404, detail=f"知识点 {kp_id} 不存在")
    name = kg.nodes[kp_id].name
    kg.remove_node(kp_id)

    job_id = _start_rebuild_job(request, f"删除知识点「{name}」", kg, base_kg=original)
    return {"message": f"已提交删除知识点「{name}」，后台重建模型中", "job_id": job_id}


@router.post("/kg/edges")
def add_kg_edge(payload: KGEdgeCreate, request: Request):
    require_admin(request)
    """动态添加前置依赖关系（重建成功后与模型共同生效）"""
    original = request.app.state.kg
    kg = copy.deepcopy(original)
    if not kg.add_edge(payload.pre_id, payload.post_id):
        raise HTTPException(status_code=400,
                            detail="添加依赖失败：节点不存在、自环或依赖已存在")

    job_id = _start_rebuild_job(request, '更新知识点前置依赖', kg, base_kg=original)
    return {'job_id': job_id, "message": '新依赖将在模型重建成功后生效'}


@router.delete("/kg/edges")
def delete_kg_edge(payload: KGEdgeCreate = Body(...), request: Request = None):
    require_admin(request)
    """动态删除前置依赖关系（重建成功后与模型共同生效）"""
    original = request.app.state.kg
    kg = copy.deepcopy(original)
    if not kg.remove_edge(payload.pre_id, payload.post_id):
        raise HTTPException(status_code=400,
                            detail="删除依赖失败：节点不存在或该依赖不存在")

    job_id = _start_rebuild_job(request, '更新知识点前置依赖', kg, base_kg=original)
    return {'job_id': job_id, "message": '依赖删除将在模型重建成功后生效'}
