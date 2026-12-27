"""Real GoTrue regression: logout must precede ban. Loopback Docker only."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import jwt
import pytest
from supabase_auth import SyncGoTrueClient

from app.services import account_data as accounts
from test_doors_account_data import PgClient, world
from test_stage2_database import database, query

SECRET='doors-local-gotrue-fixture-secret-32-characters'
IMAGE='public.ecr.aws/supabase/gotrue:v2.198.0'


@pytest.fixture(scope='module')
def gotrue(database):
    if not shutil.which('docker') or subprocess.run(['docker','info'],capture_output=True).returncode:
        pytest.skip('Local GoTrue proof requires a running Docker daemon')
    # The image comes from a public registry that refuses pulls when its data limit for the runner's
    # address is used up (seen twice on CI). That says nothing about this code: skip, loudly.
    if subprocess.run(['docker','image','inspect',IMAGE],capture_output=True).returncode:
        pulled=subprocess.run(['docker','pull',IMAGE],capture_output=True,text=True)
        if pulled.returncode:
            if 'toomanyrequests' in pulled.stderr:
                pytest.skip('Local GoTrue proof skipped: the registry refused the image (toomanyrequests)')
            raise RuntimeError('Could not pull the local auth image')
    port=urlsplit(database).port
    names=subprocess.check_output(['docker','ps','--filter','name=autocoach-db-check-','--format','{{.Names}}'],text=True).split()
    owner=None
    for name in names:
        binding=subprocess.check_output(['docker','port',name,'5432/tcp'],text=True).strip()
        if int(binding.rsplit(':',1)[1]) == port:
            owner=name; break
    assert owner, 'Could not identify the disposable database owned by this fixture'
    # The auth server joins the network the database is already on and reaches it by address.
    # Attaching a second network to the running database kills its published port on the CI runner.
    joined=json.loads(subprocess.check_output(['docker','inspect','--format','{{json .NetworkSettings.Networks}}',owner],text=True))
    network,address=next((key,value['IPAddress']) for key,value in joined.items())
    name='autocoach-doors-auth-'+uuid4().hex[:10]+'-server'
    try:
        admin=database.replace('postgres:db-check-local@','supabase_admin:db-check-local@')
        query(admin,"ALTER USER supabase_auth_admin WITH PASSWORD 'doors-local-auth'")
        environment={
            'GOTRUE_API_HOST':'0.0.0.0','GOTRUE_API_PORT':'9999','API_EXTERNAL_URL':'http://localhost:9999',
            'GOTRUE_DB_DRIVER':'postgres','GOTRUE_DB_DATABASE_URL':f'postgres://supabase_auth_admin:doors-local-auth@{address}:5432/postgres',
            'GOTRUE_SITE_URL':'http://localhost:3000','GOTRUE_JWT_ADMIN_ROLES':'service_role',
            'GOTRUE_JWT_AUD':'authenticated','GOTRUE_JWT_DEFAULT_GROUP_NAME':'authenticated',
            'GOTRUE_JWT_EXP':'3600','GOTRUE_JWT_SECRET':SECRET,'GOTRUE_EXTERNAL_EMAIL_ENABLED':'true',
            'GOTRUE_MAILER_AUTOCONFIRM':'true'}
        args=['docker','run','--detach','--rm','--name',name,'--network',network,'--publish','127.0.0.1::9999']
        for key,value in environment.items(): args.extend(['--env',key+'='+value])
        subprocess.run([*args,IMAGE],capture_output=True,check=True)
        binding=subprocess.check_output(['docker','port',name,'9999/tcp'],text=True).strip()
        url='http://127.0.0.1:'+binding.rsplit(':',1)[1]
        deadline=time.monotonic()+30
        with httpx.Client(timeout=1) as http:
            while True:
                try:
                    if http.get(url+'/health').is_success: break
                except httpx.HTTPError: pass
                if time.monotonic() > deadline: raise RuntimeError('Local GoTrue did not become healthy')
                time.sleep(.1)
        yield url
    finally:
        subprocess.run(['docker','rm','--force','--volumes',name],capture_output=True)


def test_r3_delete_completes_with_real_auth_and_revokes_old_session(world,gotrue,monkeypatch):
    db,old_uid,did,*_=world
    public=SyncGoTrueClient(url=gotrue,auto_refresh_token=False,persist_session=False)
    signup=public.sign_up({'email':uuid4().hex+'@example.com','password':'local-proof-password-9'})
    uid,token=signup.user.id,signup.session.access_token
    other=public.sign_up({'email':uuid4().hex+'@example.com','password':'local-proof-password-9'})
    # The real Auth service and the application's tables use this same local DB.
    query(db.url,'INSERT INTO public.users(id) VALUES (%s) ON CONFLICT DO NOTHING',(uid,))
    query(db.url,'UPDATE public.documents SET user_id=%s WHERE id=%s',(uid,did))
    service=jwt.encode({'role':'service_role','exp':int(time.time())+3600},SECRET,algorithm='HS256')
    db.auth=SyncGoTrueClient(url=gotrue,headers={'Authorization':'Bearer '+service,'apikey':service},
        auto_refresh_token=False,persist_session=False)
    real_logout=db.auth.admin.sign_out
    real_ban=db.auth.admin.update_user_by_id
    answers=[]
    def token_code():
        try:
            db.auth.get_user(token)
            return 'accepted'
        except Exception as error:
            return error.code
    def logout(*args,**kwargs):
        result=real_logout(*args,**kwargs)
        answers.append(('logout',token_code()))
        return result
    def ban(*args,**kwargs):
        result=real_ban(*args,**kwargs)
        answers.append(('ban',token_code()))
        return result
    monkeypatch.setattr(db.auth.admin,'sign_out',logout)
    monkeypatch.setattr(db.auth.admin,'update_user_by_id',ban)
    assert accounts.request_deletion(uid,token)=={'status':'deleted'}
    assert answers==[('logout','session_not_found'),('ban','session_not_found')]
    assert db.auth.get_user(other.session.access_token).user.id == other.user.id
    # Pin the real behavior that the old fake missed.
    real_ban(other.user.id,{'ban_duration':'876000h'})
    with pytest.raises(Exception) as banned:
        real_logout(other.session.access_token,scope='global')
    assert banned.value.code=='user_banned'
    db.auth.admin.delete_user(other.user.id)
    with pytest.raises(Exception) as caught: db.auth.get_user(token)
    assert caught.value.code in {'user_not_found','session_not_found'}
    assert query(db.url,'SELECT count(*) FROM public.documents WHERE user_id=%s',(uid,))==[(0,)]
    assert query(db.url,'SELECT count(*) FROM auth.users WHERE id=%s',(uid,))==[(0,)]
