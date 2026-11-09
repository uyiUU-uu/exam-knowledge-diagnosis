"""专项训练任务：前测 -> 训练 -> 后测，并持久化学习成效。"""
import json, os, threading, uuid
from datetime import datetime
class RemediationTasks:
 def __init__(self,path):self.path=path;self.lock=threading.RLock();self.data=self._load()
 def _load(self):
  try:return json.load(open(self.path,encoding="utf-8"))
  except Exception:return {"tasks":{}}
 def _save(self):
  tmp=self.path+".tmp";json.dump(self.data,open(tmp,"w",encoding="utf-8"),ensure_ascii=False);os.replace(tmp,self.path)
 def start(self,sid,plan):
  with self.lock:
   task={"id":"RT"+uuid.uuid4().hex[:10],"student_id":str(sid),"plan":plan,"stage":"baseline","answers":[],"created_at":datetime.now().isoformat(timespec="seconds"),"completed":False};self.data["tasks"][task["id"]]=task;self._save();return task
 def submit(self,task_id,qid,correct):
  with self.lock:
   t=self.data["tasks"].get(task_id)
   if not t or t["completed"]:return None
   allowed=t["plan"].get(t["stage"],[])
   if qid not in allowed:return None
   # 网络重试不增加同一阶段同一道题的答题证据。
   if any(a["question_id"]==qid and a["stage"]==t["stage"] for a in t["answers"]):return t
   t["answers"].append({"question_id":qid,"stage":t["stage"],"correct":bool(correct)})
   if all(x in [a["question_id"] for a in t["answers"] if a["stage"]==t["stage"]] for x in allowed):
    t["stage"]={"baseline":"training","training":"posttest","posttest":"done"}[t["stage"]]
    if t["stage"]=="done":t["completed"]=True
   self._save();return t
 def result(self,task_id):
  t=self.data["tasks"].get(task_id)
  if not t:return None
  rate=lambda stage:sum(a["correct"] for a in t["answers"] if a["stage"]==stage)/max(1,sum(a["stage"]==stage for a in t["answers"]))
  return {"task_id":task_id,"stage":t["stage"],"completed":t["completed"],"baseline_accuracy":rate("baseline"),"training_accuracy":rate("training"),"posttest_accuracy":rate("posttest"),"improved":rate("posttest")>rate("baseline"),"passed":t["completed"] and rate("posttest")>=.6 and rate("training")>=.6}
 def get(self,task_id):return self.data["tasks"].get(task_id)
 def teacher_stats(self,student_ids=None):
  from api.security import same_student_id
  tasks={tid:task for tid,task in self.data["tasks"].items() if student_ids is None or any(same_student_id(task["student_id"],sid) for sid in student_ids)}
  rows=[self.result(k) for k in tasks]
  completed=[x for x in rows if x["completed"]]
  avg=lambda key:round(sum(x[key] for x in completed)/len(completed),4) if completed else None
  unfinished=[]
  for tid,t in tasks.items():
   if not t["completed"]:unfinished.append({"task_id":tid,"student_id":t["student_id"],"stage":t["stage"],"created_at":t["created_at"],"failure_types":t["plan"].get("failure_types",[])})
  return {"created":len(rows),"completed":len(completed),"completion_rate":round(len(completed)/len(rows),4) if rows else 0,"baseline_average":avg("baseline_accuracy"),"posttest_average":avg("posttest_accuracy"),"average_improvement":round(sum(x["posttest_accuracy"]-x["baseline_accuracy"] for x in completed)/len(completed),4) if completed else None,"passed":sum(x["passed"] for x in completed),"pass_rate":round(sum(x["passed"] for x in completed)/len(completed),4) if completed else None,"unfinished_students":unfinished}
_DIR=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),"data")
tasks=RemediationTasks(os.path.join(_DIR,"remediation_tasks.json"))
