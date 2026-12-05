"""Bound the multipart body before Starlette spools it to temporary storage."""
from starlette.responses import JSONResponse


class UploadLimitExceeded(Exception):
    pass


class LibraryUploadLimit:
    def __init__(self, app, limit):
        self.app,self.limit=app,limit

    async def __call__(self,scope,receive,send):
        if scope['type']!='http' or scope.get('path')!='/api/library/upload':
            return await self.app(scope,receive,send)
        size=0
        async def bounded_receive():
            nonlocal size
            event=await receive()
            size+=len(event.get('body',b''))
            if size>self.limit:raise UploadLimitExceeded()
            return event
        headers=dict(scope.get('headers',[]))
        try:declared=int(headers.get(b'content-length',b'0'))
        except ValueError:declared=self.limit+1
        if declared>self.limit:
            return await JSONResponse({'detail':{'code':'upload_body_too_large'}},status_code=413)(scope,receive,send)
        try:return await self.app(scope,bounded_receive,send)
        except UploadLimitExceeded:
            return await JSONResponse({'detail':{'code':'upload_body_too_large'}},status_code=413)(scope,receive,send)
