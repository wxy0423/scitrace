"""Private bounded-lifetime parsing process; never calls a model or network."""
import base64
import json
import sys
from .fulltext import extract

if __name__=='__main__':
    value=json.loads(sys.stdin.read())
    try:result={'ok':True,'value':extract(value['filename'],base64.b64decode(value['data'],validate=True))}
    except ValueError as exc:result={'ok':False,'error':str(exc)}
    print(json.dumps(result,ensure_ascii=False))
