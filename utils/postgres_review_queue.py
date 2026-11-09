"""PostgreSQL 人工复核队列。"""
import json, uuid, threading
from datetime import datetime
from functools import wraps
from contextlib import contextmanager


def _serialized(method):
 @wraps(method)
 def call(self,*args,**kwargs):
  with self._lock:
   try:return method(self,*args,**kwargs)
   except Exception:
    self.conn.rollback();raise
 return call


class PostgresReviewQueue:
 def __init__(self,url):
  import psycopg;self.conn=psycopg.connect(url)
  self._lock=threading.RLock()
 @contextmanager
 def decision_lock(self,item_id):
  # Session locks survive the separate grade/queue commits in the API flow.
  key=json.dumps(['review-decision',str(item_id)])
  with self._lock:
   locked=False
   try:
    with self.conn.cursor() as c:
     c.execute('SELECT pg_advisory_lock(hashtextextended(current_schema() || %s,0))',(key,))
    locked=True
    yield
   finally:
    self.conn.rollback()
    if locked:
     with self.conn.cursor() as c:
      c.execute('SELECT pg_advisory_unlock(hashtextextended(current_schema() || %s,0))',(key,))
     self.conn.commit()
 @_serialized
 def enqueue(self,student_id,items,session_id=None):
  added=0
  for x in sorted(items,key=lambda item:str(item.get('question_id',''))):
   qid=str(x.get("question_id","") or "")
   if not qid:continue
   with self.conn.cursor() as c:
    key=json.dumps(['pending-review',str(student_id),session_id,qid])
    c.execute('SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || %s,0))',(key,))
    c.execute("SELECT 1 FROM review_items WHERE student_id=%s AND question_id=%s AND session_id IS NOT DISTINCT FROM %s AND status='pending'",(str(student_id),qid,session_id))
    if c.fetchone():continue
    item={"id":"RV"+uuid.uuid4().hex[:10],"student_id":str(student_id),"session_id":session_id,"question_id":qid,"qtype":x.get("qtype",""),"reason":x.get("reason",""),"answer":str(x.get("answer","") or "")[:2000],"auto_score":x.get("auto_score"),"status":"pending","created_at":datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    c.execute("INSERT INTO review_items(id,student_id,session_id,question_id,status,payload,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s)",(item["id"],item["student_id"],session_id,qid,"pending",json.dumps(item,ensure_ascii=False),item["created_at"]));added+=1
  self.conn.commit();return added
 @_serialized
 def list_items(self,status=None,student_id=None,session_id=None):
  query="SELECT payload FROM review_items WHERE 1=1";args=[]
  for col,val in (("status",status),("student_id",student_id),("session_id",session_id)):
   if val is not None:query+=" AND "+col+"=%s";args.append(str(val))
  query+=" ORDER BY created_at DESC"
  with self.conn.cursor() as c:c.execute(query,args);return [r[0] for r in c.fetchall()]
 def decide(self,item_id,verdict,score=None,reviewer="teacher",comment=""):
  if verdict not in {"correct","wrong","partial"}:raise ValueError("非法裁决")
  with self._lock:
   try:
    with self.conn.cursor() as c:
     c.execute("SELECT payload,status FROM review_items WHERE id=%s FOR UPDATE",(item_id,));row=c.fetchone()
     if not row:
      self.conn.commit();return None
     if row[1]!="pending":raise ValueError("该题已完成复核，请刷新结果")
     item=dict(row[0]);item.update({"status":"resolved","verdict":verdict,"score":1 if verdict=="correct" else 0 if verdict=="wrong" else score,"reviewer":reviewer,"comment":comment,"decided_at":datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
     c.execute("UPDATE review_items SET status='resolved',payload=%s,decided_at=now() WHERE id=%s AND status='pending'",(json.dumps(item,ensure_ascii=False),item_id))
     if c.rowcount!=1:raise ValueError("该题已完成复核，请刷新结果")
    self.conn.commit();return item
   except Exception:
    self.conn.rollback();raise
 @_serialized
 def stats(self):
  with self.conn.cursor() as c:c.execute("SELECT status,count(*) FROM review_items GROUP BY status");d=dict(c.fetchall())
  return {"total":sum(d.values()),"pending":d.get("pending",0),"resolved":d.get("resolved",0)}
def create_review_queue(url):return PostgresReviewQueue(url)
