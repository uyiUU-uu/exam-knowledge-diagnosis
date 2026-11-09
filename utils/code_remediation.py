"""代码失败类型 -> 前测、变式训练、后测题组的可复用编排。"""
from utils.question_bank import get_questions

FAILURE_KPS={"timeout":[23,24],"runtime_error":[40,42],"resource_limit":[36,46],"wrong_answer":[23,27]}

def build_plan(failure_types):
    kps=[]
    for kind in failure_types:
        for kp in FAILURE_KPS.get(kind,[]):
            if kp not in kps:kps.append(kp)
    questions=[]
    for kp in kps:
        questions.extend(get_questions(kp_id=kp,limit=10))
    unique=[];seen=set()
    for q in questions:
        if q["id"] not in seen:seen.add(q["id"]);unique.append(q["id"])
    return {"failure_types":sorted(failure_types),"kp_ids":kps,"baseline":unique[:1],"training":unique[1:4],"posttest":unique[4:5],"completion_rule":"完成训练题后作答后测；后测正确且专项正确率≥60% 视为达标"}
