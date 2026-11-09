"""无第三方依赖的签名访问令牌与角色校验。"""
import base64, hashlib, hmac, json, time

ROLES={"student","teacher","admin"}
def issue_token(user_id,role,secret,ttl=28800):
 if role not in ROLES:raise ValueError("非法角色")
 payload={"sub":str(user_id),"role":role,"exp":int(time.time()+ttl)}
 body=base64.urlsafe_b64encode(json.dumps(payload,separators=(",",":")).encode()).decode().rstrip("=")
 sig=hmac.new(secret.encode(),body.encode(),hashlib.sha256).hexdigest()
 return body+"."+sig
def verify_token(token,secret):
 try:
  body,sig=token.rsplit(".",1);expected=hmac.new(secret.encode(),body.encode(),hashlib.sha256).hexdigest()
  if not hmac.compare_digest(sig,expected):raise ValueError("签名无效")
  data=json.loads(base64.urlsafe_b64decode(body+"="*(-len(body)%4)))
  if data.get("role") not in ROLES or data.get("exp",0)<time.time():raise ValueError("令牌已失效")
  return data
 except (ValueError,KeyError,json.JSONDecodeError,UnicodeDecodeError):raise ValueError("访问令牌无效")
def require_role(claims,*roles):
 if claims.get("role") not in roles:raise PermissionError("权限不足")
