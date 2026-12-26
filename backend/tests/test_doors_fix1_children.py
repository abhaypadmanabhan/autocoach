"""CPU, output, environment and concurrency regressions from review."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
import os
from pathlib import Path
import resource
import subprocess
import sys
import threading
import time
from unittest.mock import Mock
import zlib

from pptx import Presentation
import pytest

from app.services import safe_files
from test_page_aware_ingestion import _pdf_with_pages


@pytest.mark.parametrize('cpus',[16,32])
def test_r1_ordinary_files_on_many_cpu_hosts(monkeypatch,tmp_path,cpus):
    real=subprocess.Popen
    library=tmp_path/'cpus.so'
    if sys.platform=='linux':
        subprocess.run(['cc','-shared','-fPIC','-o',str(library),str(Path(__file__).parent/'fixtures/extraction_cpus.c'),'-ldl'],check=True)
    seen=[]
    def launch(command,**kwargs):
        env=kwargs['env']
        assert all(env.get(k)=='1' for k in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','MKL_NUM_THREADS'))
        seen.append(True)
        if sys.platform=='linux': kwargs['env']={**env,'LD_PRELOAD':str(library),'FAKE_CPUS':str(cpus)}
        return real(command,**kwargs)
    monkeypatch.setattr(safe_files.subprocess,'Popen',launch)
    caps={'pdf_pages':1500,'pptx_slides':500,'unzipped_bytes':209715200}
    pdf=tmp_path/'normal.pdf'; pdf.write_bytes(_pdf_with_pages(['one','two','three']))
    deck=Presentation(); deck.slides.add_slide(deck.slide_layouts[5]).shapes.title.text='Ordinary slide'
    pptx=tmp_path/'normal.pptx'; deck.save(pptx)
    assert safe_files.run_child(['pdf',str(pdf),json.dumps(caps)],seconds=20,memory_bytes=805306368)['count']==3
    assert safe_files.run_child(['pptx',str(pptx),json.dumps(caps)],seconds=20,memory_bytes=805306368)['count']==1
    assert len(seen)==2


def test_r13_parent_secrets_absent_in_child(monkeypatch):
    real=subprocess.Popen
    monkeypatch.setenv('DOORS_PARENT_SECRET','private-marker')
    def launch(_command,**kwargs):
        return real([sys.executable,'-c',"import os,json; print(json.dumps({'absent': 'DOORS_PARENT_SECRET' not in os.environ}))"],**kwargs)
    monkeypatch.setattr(safe_files.subprocess,'Popen',launch)
    assert safe_files.run_child([],seconds=5,memory_bytes=805306368)['absent']


def test_r13_only_configured_children_run_at_once(monkeypatch):
    real=subprocess.Popen
    lock=threading.Lock(); live=[]; maximum=[]
    def launch(_command,**kwargs):
        process=real([sys.executable,'-c',"import time; time.sleep(.2); print('{}')"],**kwargs)
        with lock:
            live.append(process)
            maximum.append(sum(p.poll() is None for p in live))
        return process
    monkeypatch.setattr(safe_files.subprocess,'Popen',launch)
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(lambda _: safe_files.run_child([],seconds=5,memory_bytes=805306368),range(6)))
    assert max(maximum)==safe_files.get_settings().extraction_children_limit


def test_r4_stdout_and_stderr_are_bounded(monkeypatch):
    real=subprocess.Popen
    def launch(_command,**kwargs):
        return real([sys.executable,'-c',"import os; os.write(2,b'x'*1000000); os.write(1,b'x'*40000000)"],**kwargs)
    monkeypatch.setattr(safe_files.subprocess,'Popen',launch)
    with pytest.raises(safe_files.FileRejected,match='output'):
        safe_files.run_child([],seconds=10,memory_bytes=805306368)


def noisy_pdf(path):
    content=zlib.compress((b'-'*10000+b'. ')*10000+b' n',9)
    pages=500
    objects=[b'<< /Type /Catalog /Pages 2 0 R >>',
        b'<< /Type /Pages /Count %d /Kids [%s] >>'%(pages,b' '.join(b'%d 0 R'%(4+i) for i in range(pages))),
        b'<< /Length %d /Filter /FlateDecode >>\nstream\n%s\nendstream'%(len(content),content)]
    objects += [b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << >> /Contents 3 0 R >>']*pages
    data=bytearray(b'%PDF-1.7\n'); offsets=[]
    for i,obj in enumerate(objects,1): offsets.append(len(data)); data+=b'%d 0 obj\n'%i+obj+b'\nendobj\n'
    start=len(data); data+=b'xref\n0 %d\n0000000000 65535 f \n'%(len(objects)+1)
    for offset in offsets: data+=b'%010d 00000 n \n'%offset
    data+=b'trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n'%(len(objects)+1,start)
    path.write_bytes(data)


def test_r4_noisy_pdf_does_not_grow_parent_memory(tmp_path):
    path=tmp_path/'noisy.pdf'; noisy_pdf(path)
    program='''import json,resource,sys
from app.services import safe_files
before=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
try:
 safe_files.run_child(['pdf',sys.argv[1],json.dumps({'pdf_pages':1500})],seconds=5,memory_bytes=805306368)
except safe_files.FileRejected: pass
after=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
print(json.dumps({'growth':(after-before)/(1048576 if sys.platform=='darwin' else 1024)}))
'''
    result=subprocess.run([sys.executable,'-c',program,str(path)],capture_output=True,text=True,timeout=15)
    assert result.returncode==0,result.stderr[-500:]
    assert json.loads(result.stdout)['growth'] < 20
