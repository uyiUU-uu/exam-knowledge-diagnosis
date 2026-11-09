"""PostgreSQL 学习记录仓储。"""
import json
import threading
from functools import wraps
from datetime import datetime
from fastapi import HTTPException


def _serialized(method):
 @wraps(method)
 def call(self,*args,**kwargs):
  with self._lock:
   try:return method(self,*args,**kwargs)
   except Exception:
    self.conn.rollback();raise
 return call


def _timestamp(value):
 return value.isoformat(timespec="seconds") if hasattr(value,"isoformat") else str(value)


def _student_number(value):
 from utils.student_id import parse_student_id
 try:return parse_student_id(value)
 except HTTPException:return str(value)


class PostgresProgressTracker:
 def __init__(self,url):
  import psycopg; self.conn=psycopg.connect(url)
  self._lock=threading.RLock()
  with self.conn.cursor() as c:
   c.execute("ALTER TABLE practice_records ADD COLUMN IF NOT EXISTS submission_id TEXT")
   c.execute("ALTER TABLE practice_records ADD COLUMN IF NOT EXISTS student_answer TEXT")
   c.execute("CREATE UNIQUE INDEX IF NOT EXISTS practice_records_submission_uidx ON practice_records(student_id,submission_id) WHERE submission_id IS NOT NULL")
  self.conn.commit()
 def _student(self,sid):
  with self.conn.cursor() as c:c.execute("INSERT INTO students(student_id) VALUES (%s) ON CONFLICT(student_id) DO NOTHING",(str(sid),))
 def add_practice(self,student_id,question_id,kp_ids,correct,duration_sec=0,student_answer=None,submission_id=None):
  with self._lock:
   return self._add_practice_locked(student_id,question_id,kp_ids,correct,duration_sec,student_answer,submission_id)
 def _add_practice_locked(self,student_id,question_id,kp_ids,correct,duration_sec,student_answer,submission_id):
  if submission_id is not None and (not isinstance(submission_id,str) or not submission_id.strip() or len(submission_id)>160):
   raise HTTPException(422,"提交标识必须是有效的短字符串")
  now=datetime.now().isoformat(timespec="seconds");self._student(student_id)
  try:
   with self.conn.cursor() as c:
    c.execute("INSERT INTO practice_records(student_id,question_id,kp_ids,correct,duration_sec,answered_at,student_answer,submission_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (student_id,submission_id) WHERE submission_id IS NOT NULL DO NOTHING RETURNING id",(str(student_id),str(question_id),json.dumps(kp_ids),bool(correct),max(0,float(duration_sec)),now,student_answer,submission_id))
    inserted=c.fetchone()
    if not inserted:
     c.execute("SELECT question_id,kp_ids,correct,duration_sec,answered_at,student_answer FROM practice_records WHERE student_id=%s AND submission_id=%s",(str(student_id),submission_id))
     row=c.fetchone()
     if not row or str(row[0])!=str(question_id) or row[5]!=student_answer:
      raise HTTPException(422,"提交标识已用于另一道题或不同作答，请使用新的提交标识")
     self.conn.commit()
     return {"student_id":student_id,"question_id":row[0],"kp_ids":row[1],"correct":int(row[2]),"duration_sec":float(row[3]),"timestamp":row[4].isoformat(timespec="seconds") if hasattr(row[4],"isoformat") else row[4],"student_answer":row[5],"submission_id":submission_id,"duplicate":True}
   self.conn.commit()
  except Exception:
   self.conn.rollback();raise
  result={"student_id":student_id,"question_id":question_id,"kp_ids":kp_ids,"correct":int(bool(correct)),"duration_sec":max(0,float(duration_sec)),"timestamp":now,"student_answer":student_answer}
  if submission_id is not None:result.update({"submission_id":submission_id,"duplicate":False})
  return result
 @_serialized
 def add_snapshot(self,student_id,mastery_map):
  if not mastery_map:return
  now=datetime.now().isoformat(timespec="seconds");self._student(student_id);per={str(k):float(v) for k,v in mastery_map.items()}
  with self.conn.cursor() as c:c.execute("INSERT INTO mastery_snapshots(student_id,captured_at,average_mastery,per_kp) VALUES (%s,%s,%s,%s)",(str(student_id),now,sum(per.values())/len(per),json.dumps(per)))
  self.conn.commit()
 @_serialized
 def get_progress(self,student_id):
  with self.conn.cursor() as c:
   c.execute("SELECT answered_at::date::text,sum(duration_sec),avg(correct::int),count(*) FROM practice_records WHERE student_id=%s GROUP BY 1 ORDER BY 1",(str(student_id),));rows=c.fetchall()
   c.execute("SELECT captured_at,average_mastery FROM mastery_snapshots WHERE student_id=%s ORDER BY captured_at,id",(str(student_id),));snapshots=c.fetchall()
  self.conn.commit()
  return {"student_id":student_id,"daily_time":[{"date":d,"minutes":round(float(s)/60,1)} for d,s,a,n in rows],"accuracy_trend":[{"date":d,"accuracy":round(float(a),4),"count":n} for d,s,a,n in rows],"mastery_snapshots":[{"timestamp":_timestamp(when),"avg_mastery":round(float(average),4)} for when,average in snapshots]}
 @property
 @_serialized
 def data(self):
  """只读兼容视图，支持能力画像、解释和掌握度变化的公共分析函数。"""
  with self.conn.cursor() as c:
   c.execute("SELECT student_id,question_id,kp_ids,correct,duration_sec,answered_at,student_answer,submission_id FROM practice_records ORDER BY answered_at,id")
   practice_rows=c.fetchall()
   c.execute("SELECT student_id,captured_at,average_mastery,per_kp FROM mastery_snapshots ORDER BY captured_at,id")
   snapshot_rows=c.fetchall()
  self.conn.commit()
  records=[];study_time={};snapshots=[]
  for sid,qid,kps,correct,duration,when,answer,submission_id in practice_rows:
   kps=json.loads(kps) if isinstance(kps,str) else (kps or [])
   student_id=_student_number(sid); timestamp=_timestamp(when)
   record={"student_id":student_id,"question_id":qid,"kp_ids":[int(k) for k in kps],"correct":int(bool(correct)),"duration_sec":float(duration),"timestamp":timestamp,"student_answer":answer}
   if submission_id is not None:record["submission_id"]=submission_id
   records.append(record)
   daily=study_time.setdefault(str(student_id),{});day=timestamp[:10]
   daily[day]=round(daily.get(day,0.0)+max(0,float(duration)),1)
  for sid,when,average,per_kp in snapshot_rows:
   per_kp=json.loads(per_kp) if isinstance(per_kp,str) else (per_kp or {})
   snapshots.append({"student_id":_student_number(sid),"timestamp":_timestamp(when),"avg_mastery":round(float(average),4),"per_kp":{str(k):float(v) for k,v in per_kp.items()}})
  return {"records":records,"study_time":study_time,"snapshots":snapshots}
 @_serialized
 def get_wrongbook(self,student_id):
  """仅保留每题最近一次作答；最近一次做对即从错题本移除。"""
  with self.conn.cursor() as c:
   c.execute("""SELECT DISTINCT ON (question_id) question_id,kp_ids,answered_at,correct,student_answer
     FROM practice_records WHERE student_id=%s ORDER BY question_id,answered_at DESC,id DESC""",(str(student_id),));rows=c.fetchall()
  self.conn.commit()
  from utils.question_bank import get_question_by_id
  items=[]
  for qid,kps,answered,correct,student_answer in rows:
   if correct: continue
   q=get_question_by_id(qid)
   if not q: continue
   items.append({"question_id":qid,"kp_ids":kps or [q["kp_id"]],"difficulty":q["difficulty"],"stem":q["stem"],"options":q["options"],"error_pattern":q.get("error_pattern"),"last_wrong_at":answered.isoformat(timespec="seconds"),"student_answer":student_answer})
  return {"student_id":student_id,"wrong_count":len(items),"items":items}
def create_progress_tracker(url):return PostgresProgressTracker(url)
