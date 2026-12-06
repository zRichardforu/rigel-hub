"""Bounded extraction adapter; reads data only, including Office XML without macros."""
from backend.library.preview_worker import archive_names  # Reuse archive validation and process limits.
import csv
import io
import json
from pathlib import Path
import re
import stat
import sys
import zipfile
import xml.etree.ElementTree as ET

MAX_TEXT = 1000000
MAX_PARTS = 10000
CODE = {'.py','.cpp','.cc','.c','.h','.hpp','.js','.ts','.tsx','.jsx','.java','.rs','.go','.sh','.toml','.yaml','.yml','.json','.ini','.cfg','.conf','.xml','.html','.css','.sql','.cmake'}


def extract(path, mime, filename):
    p = Path(path); ext = Path(filename).suffix.lower()
    if p.stat().st_size > 20*1024**2:
        return {'status':'failed','reason':'Extraction input exceeds 20 MiB','segments':[]}
    segments=[]; used=0; partial=False
    def add(text, **metadata):
        nonlocal used,partial
        text=text.strip()
        if not text:return
        if len(segments)>=MAX_PARTS or used>=MAX_TEXT:partial=True;return
        if used+len(text)>MAX_TEXT:text=text[:MAX_TEXT-used];partial=True
        used+=len(text);segments.append({'text':text,**metadata})
    if ext=='.pdf' or mime=='application/pdf':
        from pypdf import PdfReader
        reader=PdfReader(p)
        partial=len(reader.pages)>100
        for i,page in enumerate(reader.pages[:100]):
            add(page.extract_text() or '',page=i+1)
        if not segments:return {'status':'image_only','reason':'No extractable text; OCR not enabled','segments':[]}
    elif ext in {'.docx','.odt','.pptx','.xlsx','.ods'}:
        with zipfile.ZipFile(p) as z:
            for i in z.infolist():
                if i.flag_bits&1 or stat.S_ISLNK(i.external_attr>>16) or i.file_size>max(1,i.compress_size)*200:
                    raise ValueError('Unsafe archive')
            archive_names((i.filename,i.file_size) for i in z.infolist())
            def root(name):
                if z.getinfo(name).file_size>5*1024**2:raise ValueError('XML member limit')
                data=z.read(name)
                if b'<!DOCTYPE' in data or b'<!ENTITY' in data:raise ValueError('XML entities disabled')
                return ET.fromstring(data)
            def local(e):return e.tag.rsplit('}',1)[-1]
            def text(e):return ''.join(x.text or '' for x in e.iter() if local(x) in {'t','span'} or (local(x)=='p' and not list(x)))
            if ext=='.docx':
                heading=''
                for n,e in enumerate(x for x in root('word/document.xml').iter() if local(x)=='p'):
                    value=text(e)
                    if any(local(x)=='pStyle' and 'Heading' in str(x.attrib) for x in e.iter()):heading=value
                    add(value,section=heading,paragraph=n+1)
            elif ext=='.pptx':
                slides=sorted((n for n in z.namelist() if re.fullmatch(r'ppt/slides/slide\d+\.xml',n)),key=lambda n:int(re.search(r'(\d+)\.xml',n)[1]))
                for n in slides:
                    slide=int(re.search(r'(\d+)\.xml',n)[1])
                    for e in root(n).iter():
                        if local(e)=='p':add(text(e),slide=slide)
            elif ext=='.xlsx':
                shared=[]
                if 'xl/sharedStrings.xml' in z.namelist():
                    shared=[text(e) for e in root('xl/sharedStrings.xml') if local(e)=='si']
                names=[e.attrib.get('name','Sheet') for e in root('xl/workbook.xml').iter() if local(e)=='sheet']
                relations={e.attrib['Id']:e.attrib['Target'] for e in root('xl/_rels/workbook.xml.rels')}
                sheets=[e for e in root('xl/workbook.xml').iter() if local(e)=='sheet']
                for sheet,sheet_name in zip(sheets,names):
                    rid=next(v for k,v in sheet.attrib.items() if k.endswith('}id'))
                    target=relations[rid];target=target.lstrip('/') if target.startswith('/') else 'xl/'+target
                    for row in root(target).iter():
                        if local(row)!='row':continue
                        cells=[];refs=[]
                        for cell in row:
                            ref=cell.attrib.get('r','');typ=cell.attrib.get('t');v=next((x.text or '' for x in cell if local(x)=='v'),'')
                            if typ=='s':v=shared[int(v)] if v else ''
                            elif typ=='inlineStr':v=text(cell)
                            cells.append(ref+'='+v);refs.append(ref)
                        if refs:add(' | '.join(cells),sheet=sheet_name,cell_range=refs[0]+':'+refs[-1])
            elif ext=='.ods':
                for sheet in root('content.xml').iter():
                    if local(sheet)!='table':continue
                    sheet_name=next((v for k,v in sheet.attrib.items() if k.endswith('}name')),'Sheet')
                    for n,row in enumerate(x for x in sheet if local(x)=='table-row'):
                        # Repeated empty cells are represented, never expanded without a bound.
                        values=[' '.join(''.join(p.itertext()) for p in cell.iter() if local(p)=='p') for cell in row]
                        add(' | '.join(values),sheet=sheet_name,row=n+1)
            else:
                for n,e in enumerate(x for x in root('content.xml').iter() if local(x) in {'p','h'}):
                    add(''.join(e.itertext()),paragraph=n+1)
    else:
        raw=p.read_bytes()
        if b'\x00' in raw:return {'status':'unsupported','reason':'Binary format has no text extractor','segments':[]}
        try:txt=raw.decode('utf-8-sig')
        except UnicodeError:return {'status':'unsupported','reason':'Only UTF-8 text supported','segments':[]}
        if ext in {'.csv','.tsv'}:
            for n,row in enumerate(csv.reader(io.StringIO(txt),delimiter='\t' if ext=='.tsv' else ',')):
                add(' | '.join(row),row=n+1)
        elif ext in CODE or filename in {'CMakeLists.txt','Makefile','Dockerfile'}:
            lines=txt.splitlines()
            for start in range(0,len(lines),20):add('\n'.join(lines[start:start+20]),line_start=start+1,line_end=min(start+20,len(lines)),filename=filename)
        else:
            heading='';paragraph=[]
            for line in txt.splitlines()+['']:
                if line.startswith('#'):
                    if paragraph:add('\n'.join(paragraph),section=heading);paragraph=[]
                    heading=line.lstrip('# ').strip()
                if not line.strip():
                    if paragraph:add('\n'.join(paragraph),section=heading);paragraph=[]
                else:paragraph.append(line)
    return {'status':'partial' if partial else 'success','segments':segments,'characters':used,'extractor':'rigel-structure-v1'}

if __name__=='__main__':
    try: result=extract(*sys.argv[1:])
    except Exception:result={'status':'failed','reason':'Invalid document or extraction resource limit','segments':[]}
    import resource
    result['worker_peak_rss_kib']=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print(json.dumps(result,ensure_ascii=False))
