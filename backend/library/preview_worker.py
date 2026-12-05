"""Parse untrusted content in a short-lived CPU/RAM limited process; never execute it."""
import resource
resource.setrlimit(resource.RLIMIT_AS,(512*1024**2,512*1024**2))
resource.setrlimit(resource.RLIMIT_CPU,(8,8))
import csv
import io
import json
from pathlib import Path, PurePosixPath
import sys
import stat
import tarfile
import zipfile
import xml.etree.ElementTree as ET


def archive_names(entries):
    seen=set();total=0;names=[]
    for name,size in entries:
        p=PurePosixPath(name)
        if p.is_absolute() or any(part in ('','.','..') for part in name.rstrip('/').split('/')) or p.parts[0].endswith(':') or '\\' in name or name.rstrip('/') in seen or len(names)>=2000:
            raise ValueError('Unsafe or ambiguous archive members')
        seen.add(name.rstrip('/'));total+=size
        if total>100*1024**2:raise ValueError('Archive expansion limit')
        names.append({'name':name,'size':size})
    return names


def generate(path,mime,name):
    p=Path(path);ext=Path(name).suffix.lower()
    if p.stat().st_size>20*1024**2:return {'kind':'unsupported','reason':'Preview input exceeds 20 MiB; download available'}
    if mime.startswith('image/') and ext!='.svg':
        from PIL import Image
        Image.MAX_IMAGE_PIXELS=20000000
        import base64
        with Image.open(p) as im:
            width,height=im.size
            im.thumbnail((512,512));buffer=io.BytesIO();im.convert('RGB').save(buffer,format='JPEG',quality=80)
        return {'kind':'image','width':width,'height':height,'thumbnail_base64':base64.b64encode(buffer.getvalue()).decode()}
    if mime=='application/pdf':
        from pypdf import PdfReader
        reader=PdfReader(p)
        sections=[];remaining=100000
        for number in range(min(20,len(reader.pages))):
            text=(reader.pages[number].extract_text() or '')[:min(10000,remaining)]
            sections.append({'page':number+1,'text':text});remaining-=len(text)
            if remaining<=0:break
        return {'kind':'pdf','pages':len(reader.pages),'sections':sections,'text':'\n'.join('[Page '+str(section['page'])+']\n'+section['text'] for section in sections)}
    if mime.startswith('audio/'):return {'kind':'audio'}
    if mime.startswith('video/') and ext in ('.mp4','.webm','.ogg'):return {'kind':'video'}
    if ext in ('.zip','.docx','.odt','.xlsx','.ods','.pptx'):
        with zipfile.ZipFile(p) as z:
            for i in z.infolist():
                if i.flag_bits & 1 or stat.S_ISLNK(i.external_attr>>16) or i.file_size>max(1,i.compress_size)*200:
                    raise ValueError('Unsafe archive member')
            names=archive_names((i.filename,i.file_size) for i in z.infolist())
            if ext=='.zip':return {'kind':'archive','entries':names}
            text=[]
            for i in z.infolist():
                if i.filename in ('word/document.xml','content.xml','xl/sharedStrings.xml') or i.filename.startswith(('ppt/slides/slide','xl/worksheets/sheet')) and i.filename.endswith('.xml'):
                    if i.file_size>5*1024**2:continue
                    root=ET.fromstring(z.read(i))
                    for el in root.iter():
                        if el.tag.rsplit('}',1)[-1] in ('t','p','v') and el.text:text.append(el.text[:2000])
                        if sum(map(len,text))>100000:break
                    if sum(map(len,text))>100000:break
            return {'kind':'document','text':'\n'.join(text)[:100000],'bounded':True}
    if name.lower().endswith(('.tar.gz','.tgz')):
        with tarfile.open(p,'r:gz') as t:
            def members():
                for i in t:
                    if i.issym() or i.islnk() or not (i.isfile() or i.isdir()):raise ValueError('Archive link or special file')
                    yield i.name,i.size
            return {'kind':'archive','entries':archive_names(members())}
    raw=p.read_bytes()[:200000]
    if b'\x00' in raw:return {'kind':'unsupported','reason':'Binary format has no preview provider'}
    try:text=raw.decode('utf-8')[:100000]
    except UnicodeError:return {'kind':'unsupported','reason':'Unsupported text encoding'}
    if ext in ('.csv','.tsv'):
        rows=[]
        for row in csv.reader(io.StringIO(text),delimiter='\t' if ext=='.tsv' else ','):
            rows.append([c[:1000] for c in row[:30]])
            if len(rows)>=100:break
        return {'kind':'table','rows':rows,'text':text,'bounded':True}
    # HTML, SVG and Markdown are returned only as escaped text, never trusted markup.
    return {'kind':'text','text':text,'truncated':p.stat().st_size>len(raw)}


if __name__=='__main__':
    try:result=generate(*sys.argv[1:])
    except Exception:result={'kind':'unsupported','reason':'Invalid, unsafe or unsupported file'}
    print(json.dumps(result,ensure_ascii=False))
