import base64, hashlib, hmac, os
def hash_password(password):
 if len(password)<8:raise ValueError("密码至少 8 位")
 salt=os.urandom(16); key=hashlib.pbkdf2_hmac("sha256",password.encode(),salt,200000)
 return base64.b64encode(salt+key).decode()
def verify_password(password,stored):
 try:
  raw=base64.b64decode(stored);return hmac.compare_digest(raw[16:],hashlib.pbkdf2_hmac("sha256",password.encode(),raw[:16],200000))
 except Exception:return False
