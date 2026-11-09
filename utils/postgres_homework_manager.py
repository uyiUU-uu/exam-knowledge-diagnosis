"""PostgreSQL 作业仓储；行锁及稳定练习标识保护并发/重试。

作业与练习使用不同连接；失败会回滚作业，已保存练习可幂等重试，
不构成跨仓储原子事务。
"""
import json
import threading
from datetime import datetime
from functools import wraps
from utils.homework_submission import homework_submission_id

def _transaction(method):
 @wraps(method)
 def call(self,*args,**kwargs):
  with self._lock:
   try:
    result=method(self,*args,**kwargs)
    self.conn.commit();return result
   except Exception:
    self.conn.rollback();raise
 return call

def _target_students(target):
 return [s.strip() for s in str(target).removeprefix("students:").split(",") if s.strip()] if str(target).startswith("students:") else []
class PostgresHomeworkManager:
 def __init__(self,url):
  import psycopg;self.conn=psycopg.connect(url)
  self._lock=threading.RLock()
 def _all(self):
  with self.conn.cursor() as c:c.execute("SELECT payload FROM homeworks ORDER BY created_at DESC");return [x[0] for x in c.fetchall()]
 def _get(self,hw_id,for_update=False):
  with self.conn.cursor() as c:
   c.execute("SELECT payload FROM homeworks WHERE id=%s"+(" FOR UPDATE" if for_update else ""),(hw_id,));row=c.fetchone()
  return row[0] if row else None
 @_transaction
 def create(self,title,question_ids,deadline="",target="all",owner_id=None):
  x={"id":"HW"+datetime.now().strftime("%Y%m%d%H%M%S%f"),"title":title,"question_ids":question_ids,"deadline":deadline,"target":target,"created_at":datetime.now().isoformat(timespec="seconds"),"submissions":{}}
  if owner_id is not None:x["owner_id"]=str(owner_id)
  with self.conn.cursor() as c:c.execute("INSERT INTO homeworks(id,title,question_ids,deadline,target,created_at,payload) VALUES (%s,%s,%s,%s,%s,%s,%s)",(x["id"],title,json.dumps(question_ids),deadline,target,x["created_at"],json.dumps(x,ensure_ascii=False)))
  return x
 @_transaction
 def list_all(self,total_students):
  return [{"id":x["id"],"title":x["title"],"question_count":len(x["question_ids"]),"deadline":x["deadline"],"created_at":x["created_at"],"submitted":len(x.get("submissions",{})),"total_students":len(_target_students(x.get("target","all"))) or total_students,"avg_score":None,"owner_id":x.get("owner_id"),"target":x.get("target","all")} for x in self._all()]
 @_transaction
 def get_pending(self,student_id):
  from api.security import same_student_id
  sid=str(student_id);p=[];d=[]
  for x in self._all():
   if _target_students(x.get("target","all")) and not any(same_student_id(sid,target) for target in _target_students(x.get("target","all"))):continue
   item={"id":x["id"],"title":x["title"],"question_count":len(x["question_ids"]),"deadline":x["deadline"]}
   submission=next((v for s,v in x.get("submissions",{}).items() if same_student_id(s,sid)),None)
   if submission:d.append({**item,"score":submission["score"],"total":submission["total"],"submitted_at":submission["submitted_at"]})
   else:p.append(item)
  return {"pending":p,"done":d}
 @_transaction
 def get_detail(self,hw_id,hide_answer=True,student_id=None):
  from api.security import same_student_id
  x=self._get(hw_id)
  if not x:return None
  if student_id is not None and _target_students(x.get("target","all")) and not any(same_student_id(student_id,target) for target in _target_students(x.get("target","all"))):return None
  from utils.question_bank import get_question_by_id
  qs=[]
  for qid in x["question_ids"]:
   q=get_question_by_id(qid)
   if q:
    q=dict(q)
    if hide_answer:
     for key in ("answer","analysis","correct_answer","reference_code","solution"):q.pop(key,None)
    qs.append(q)
  result={**x,"questions":qs}
  if student_id is not None:
   result["submissions"]={sid:dict(sub) for sid,sub in x.get("submissions",{}).items() if same_student_id(sid,student_id)}
   result.pop("target",None);result.pop("owner_id",None)
  return result
 @_transaction
 def submit(self,hw_id,student_id,answers,tracker,duration_sec=0):
  from api.security import same_student_id
  # The database row lock also serializes JSON updates in other processes.
  x=self._get(hw_id,for_update=True)
  if not x:return None
  targets=_target_students(x.get("target","all"))
  if targets and not any(same_student_id(student_id,target) for target in targets):return None
  # Reject non-serializable answers before committing practice evidence.
  json.dumps(answers,ensure_ascii=False)
  from utils.question_bank import get_question_by_id
  total=len(x["question_ids"]); per=round(float(duration_sec)/total,1) if total else 0; score=0; results=[]
  for qid in x["question_ids"]:
   q=get_question_by_id(qid)
   if not q:continue
   ok=str(answers.get(qid," ")).strip().upper()==str(q["answer"]).strip().upper();score+=int(ok)
   tracker.add_practice(student_id,qid,[q["kp_id"]],ok,per,student_answer=str(answers.get(qid,"")),
                        submission_id=homework_submission_id(hw_id,student_id,qid,answers))
   results.append({"question_id":qid,"correct":ok,"correct_answer":q["answer"],"analysis":q["analysis"],"error_pattern":q.get("error_pattern")})
  x.setdefault("submissions",{})[str(student_id)]={"submitted_at":datetime.now().isoformat(timespec="seconds"),"answers":answers,"score":score,"total":total}
  with self.conn.cursor() as c:c.execute("UPDATE homeworks SET payload=%s WHERE id=%s",(json.dumps(x,ensure_ascii=False),hw_id))
  return {"score":score,"total":total,"results":results}
def create_homework_manager(url):return PostgresHomeworkManager(url)
