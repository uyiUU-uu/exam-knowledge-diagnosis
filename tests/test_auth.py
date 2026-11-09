import pytest
from utils.auth import issue_token,verify_token,require_role
def test_signed_token_and_role():
 c=verify_token(issue_token("S001","student","secret",60),"secret");assert c["sub"]=="S001"
 with pytest.raises(PermissionError):require_role(c,"teacher")
def test_token_rejects_tampering():
 with pytest.raises(ValueError):verify_token(issue_token("S001","student","secret",60)+"x","secret")
