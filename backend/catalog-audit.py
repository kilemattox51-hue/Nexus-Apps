import pathlib, zipfile, json, io, hashlib, re, os, time, concurrent.futures, urllib.parse, urllib.request, urllib.error, collections, socket, ipaddress, threading, html
from PIL import Image, ImageStat
ROOT=pathlib.Path('.')
MAX_IMAGE=20*1024*1024
Image.MAX_IMAGE_PIXELS=40_000_000
cache={}
lock=threading.Lock()
host_locks=collections.defaultdict(lambda:threading.Semaphore(3))
UA='Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36'
PLATFORMS={'windows','linux','mac','android','ios'}
def safe_url(url):
    p=urllib.parse.urlsplit(url)
    if p.scheme!='https' or not p.hostname or p.username or p.password or p.port not in (None,443): raise ValueError('not a public HTTPS URL')
    h=p.hostname.lower()
    if h=='localhost' or h.endswith(('.local','.internal','.localhost')): raise ValueError('nonpublic host')
    for addr in socket.getaddrinfo(h,443,type=socket.SOCK_STREAM):
        if not ipaddress.ip_address(addr[4][0]).is_global: raise ValueError('nonpublic address')
    return p
class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        safe_url(newurl)
        return super().redirect_request(req,fp,code,msg,headers,newurl)
opener=urllib.request.build_opener(SafeRedirect())
def get(url,limit=65536,range_request=True):
    p=safe_url(url)
    headers={'User-Agent':UA,'Accept':'*/*','Accept-Encoding':'identity'}
    if range_request: headers['Range']='bytes=0-'+str(limit-1)
    with host_locks[p.hostname]:
        with opener.open(urllib.request.Request(url,headers=headers),timeout=12) as r:
            return r.status,r.geturl(),dict(r.headers.items()),r.read(limit)
def signature(b):
    if b.startswith(b'MZ'): return 'pe'
    if b.startswith(bytes.fromhex('d0cf11e0a1b11ae1')): return 'ole'
    if b.startswith(b'!<arch>\n'): return 'deb'
    if b.startswith(bytes.fromhex('edabeedb')): return 'rpm'
    if b.startswith(b'\x7fELF'): return 'elf'
    if b.startswith((b'PK\x03\x04',b'PK\x05\x06',b'PK\x07\x08')): return 'zip'
    if b.startswith(b'\x1f\x8b'): return 'gzip'
    if b.startswith(b'BZh'): return 'bzip2'
    if b.startswith(bytes.fromhex('fd377a585a00')): return 'xz'
    if b.startswith(bytes.fromhex('28b52ffd')): return 'zstd'
    if b.startswith(b'xar!'): return 'pkg'
    if b.startswith(b'7z\xbc\xaf\x27\x1c'): return '7z'
    if b.startswith(b'Rar!'): return 'rar'
    if b[257:262]==b'ustar': return 'tar'
    if re.match(br'\s*(?:<!doctype\s+html|<html|<\?xml|<head|<body)',b[:500],re.I): return 'html'
    return 'unknown'
def result(state,reason,**kw): return dict(state=state,reason=reason,**kw)
def classify(url,osname):
    try: p=safe_url(url)
    except ValueError as e: return result('broken','invalid URL: '+str(e))
    except Exception as e: return result('uncertain','DNS/network validation: '+str(e))
    host=p.hostname.lower()
    if host in ('apps.apple.com','itunes.apple.com'):
        if osname not in ('ios','mac'): return result('broken','Apple listing on wrong platform')
        m=re.search(r'/id(\d+)',p.path)
        if not m:return result('broken','missing App Store ID')
        country=p.path.split('/')[1] if re.match(r'^/[a-z]{2}/',p.path) else 'us'
        lookup='https://itunes.apple.com/lookup?'+urllib.parse.urlencode({'id':m.group(1),'country':country,'entity':'software' if osname=='ios' else 'macSoftware'})
        try:
            _,_,_,body=get(lookup,2*1024*1024,False)
            app=next((a for a in json.loads(body).get('results',[]) if str(a.get('trackId'))==m.group(1)),None)
            return result('store','official App Store listing',app_title=app.get('trackName'),publisher=app.get('sellerName'),artwork=app.get('artworkUrl512')) if app else result('broken','App Store listing unavailable in '+country)
        except Exception as e:return result('uncertain','App Store lookup: '+str(e))
    if host=='play.google.com':
        if osname!='android':return result('broken','Google Play listing on wrong platform')
        pkg=urllib.parse.parse_qs(p.query).get('id',[''])[0]
        if not re.fullmatch(r'[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+',pkg):return result('broken','missing Play package ID')
        try:
            _,final,_,body=get(url,512*1024,False)
            page=body.decode('utf-8','replace')
            title=re.search(r'<title[^>]*>(.*?)</title>',page,re.I|re.S)
            title=html.unescape(title.group(1)).strip() if title else ''
            if re.search(r'not found|item not available|error|sign in',title,re.I):return result('broken','Google Play unavailable: '+title[:100])
            if pkg in page and ('Google Play' in title or 'og:title' in page):return result('store','official Google Play listing',app_title=title[:200])
            return result('uncertain','Google Play page identity not established',final=final)
        except urllib.error.HTTPError as e:return result('broken' if e.code in (404,410) else 'uncertain','Google Play HTTP '+str(e.code))
        except Exception as e:return result('uncertain','Google Play: '+str(e))
    if host in ('apps.microsoft.com','www.microsoft.com') and ('/store/' in p.path or host=='apps.microsoft.com'):
        if osname!='windows':return result('broken','Microsoft Store link on wrong platform')
        try:
            _,final,_,body=get(url,128*1024,False)
            if re.search(r'product not found|page not found',body.decode('utf-8','ignore'),re.I):return result('broken','Microsoft Store listing not found')
            return result('uncertain','Microsoft Store page is not a direct installer',final=final)
        except urllib.error.HTTPError as e:return result('broken' if e.code in (404,410) else 'uncertain','HTTP '+str(e.code))
        except Exception as e:return result('uncertain',str(e))
    if host=='github.com' and re.search(r'/(?:archive|zipball|tarball)/',p.path):return result('broken','source archive, not installer')
    if host=='github.com' and re.search(r'/releases/(?:tag/[^/]+/?|latest/?|)$',p.path):return result('broken','release webpage, not package')
    for attempt in range(2):
        try:
            _,final,h,b=get(url,65536,True)
            kind=signature(b)
            if kind=='html':
                return result('broken','HTML webpage instead of package',final=final)
            ct=next((v for k,v in h.items() if k.lower()=='content-type'),'').lower()
            cd=next((v for k,v in h.items() if k.lower()=='content-disposition'),'')
            names=urllib.parse.unquote(urllib.parse.urlsplit(final).path+' '+p.path+' '+cd).lower()
            if 'text/html' in ct or 'application/json' in ct:return result('broken','non-package content type '+ct,final=final)
            allowed={'windows':{'pe','ole','zip','7z','rar'},'linux':{'deb','rpm','elf','gzip','bzip2','xz','zstd','zip','tar','7z'},'mac':{'pkg','zip','gzip','bzip2','xz','tar'},'android':{'zip'},'ios':set()}
            if kind in allowed.get(osname,set()):
                if osname=='android' and not re.search(r'\.(apk|apks|xapk)(?:[ ?";/]|$)',names):return result('uncertain','ZIP not identified as APK',final=final)
                return result('direct','package signature '+kind,final=final,content_type=ct)
            if osname=='mac' and re.search(r'\.dmg(?:[ ?";/]|$)',names) and ('application/' in ct or 'binary/' in ct) and len(b)>1024:
                # Disk image UDIF signature is normally at the end; check suffix range separately.
                try:
                    with host_locks[p.hostname]:
                        req=urllib.request.Request(url,headers={'User-Agent':UA,'Accept-Encoding':'identity','Range':'bytes=-512'})
                        with opener.open(req,timeout=12) as r:
                            tail=r.read(512)
                            if r.status==206 and tail.startswith(b'koly'):return result('direct','UDIF disk image footer',final=final)
                except Exception:pass
                return result('uncertain','DMG endpoint returned binary but footer not verified',final=final)
            if kind!='unknown':return result('broken','package signature '+kind+' incompatible with '+osname,final=final)
            return result('uncertain','unrecognized binary signature; '+ct,final=final)
        except urllib.error.HTTPError as e:
            if e.code in (404,410):return result('broken','HTTP '+str(e.code))
            if e.code in (400,401,403,405,416,429,451) or e.code>=500:
                if attempt==0:time.sleep(0.3);continue
                return result('uncertain','HTTP '+str(e.code))
            return result('uncertain','HTTP '+str(e.code))
        except Exception as e:
            if attempt==0:time.sleep(0.3);continue
            return result('uncertain',type(e).__name__+': '+str(e)[:180])
def inspect(path):
    row={'file':path.name,'issues':[],'image':{},'links':[]}
    stem=path.stem
    try:
        with zipfile.ZipFile(path) as z:
            infos=z.infolist()
            if any(i.file_size>50*1024*1024 for i in infos) or sum(i.file_size for i in infos)>100*1024*1024:raise ValueError('oversized archive')
            if z.testzip() is not None:raise ValueError('CRC error')
            names=[i.filename for i in infos if not i.is_dir()]
            if len(set(names))!=len(names) or any('..' in pathlib.PurePosixPath(n).parts or n.startswith(('/','\\')) or '\\' in n for n in names):raise ValueError('unsafe archive paths')
            want=stem+'/'+stem+'.json'
            js=[n for n in names if n.lower().endswith('.json')]
            if want in names: jname=want
            elif len(js)==1:jname=js[0];row['issues'].append('noncanonical JSON path: '+jname)
            else:raise ValueError('missing or ambiguous metadata JSON')
            m=json.loads(z.read(jname))
            if not isinstance(m,dict):raise ValueError('metadata is not an object')
            row['metadata']={k:m.get(k) for k in ('id','name','category','publisher','version','released','icon','screenshots')}
            for k in ('id','name','category','publisher','version','description','released','users','size','icon','screenshots','installer'):
                if k not in m or m[k] is None or m[k]=='':row['issues'].append('missing '+k)
            if m.get('category') not in ('Games','Productivity','Multimedia','System Utilities'):row['issues'].append('unexpected category')
            if m.get('icon')!='icon.png':row['issues'].append('noncanonical icon reference')
            icon=stem+'/icon.png'
            if icon not in names:
                candidates=[n for n in names if pathlib.PurePosixPath(n).stem.lower()=='icon' and pathlib.PurePosixPath(n).suffix.lower() in ('.png','.jpg','.jpeg','.webp','.ico')]
                if len(candidates)==1: icon=candidates[0];row['issues'].append('noncanonical icon path: '+icon)
                else: icon=None;row['issues'].append('missing/ambiguous icon')
            if icon:
                try:
                    data=z.read(icon)
                    if len(data)>MAX_IMAGE:raise ValueError('oversized image')
                    with Image.open(io.BytesIO(data)) as im:
                        fmt=im.format; im.verify()
                    with Image.open(io.BytesIO(data)) as im:
                        rgba=im.convert('RGBA');rgba.load()
                        w,h=rgba.size
                        sample=rgba.resize((32,32))
                        alpha=rgba.getchannel('A')
                        ext=alpha.getextrema()
                        row['image']={'path':icon,'format':fmt,'width':w,'height':h,'sha256':hashlib.sha256(data).hexdigest(),'pixel_hash':hashlib.sha256(sample.tobytes()).hexdigest(),'alpha':list(ext)}
                        if fmt!='PNG':row['issues'].append('icon not PNG')
                        if min(w,h)<64:row['issues'].append('low-resolution icon')
                        if max(w,h)>3*min(w,h):row['issues'].append('unusual icon aspect ratio')
                        if ext[1]==0:row['issues'].append('fully transparent icon')
                        if len(set(sample.getdata()))<3:row['issues'].append('blank or nearly solid icon')
                except Exception as e:row['issues'].append('unreadable icon: '+str(e)[:100])
            installer=m.get('installer')
            if not isinstance(installer,dict):row['issues'].append('invalid installer mapping')
            else:
                for osname,urls in installer.items():
                    if osname not in PLATFORMS:row['issues'].append('unexpected platform '+str(osname))
                    if isinstance(urls,str):urls=[urls]
                    if not isinstance(urls,list):row['issues'].append('invalid installer values '+str(osname));continue
                    for url in urls:
                        if isinstance(url,str) and url.strip():row['links'].append({'os':osname,'url':url})
                        else:row['issues'].append('empty or malformed installer '+str(osname))
            if not row['links']:row['issues'].append('no installer URLs')
    except Exception as e:row['issues'].append('archive error: '+str(e))
    return row
if __name__ == '__main__':
    paths=sorted(ROOT.glob('*.zip'),key=lambda p:p.name.casefold())
    rows=[inspect(p) for p in paths]
    keys=sorted({(l['url'],l['os']) for r in rows for l in r['links']})
    def check(key):
        url,osname=key
        if osname not in PLATFORMS:return key,result('broken','unknown platform')
        return key,classify(url,osname)
    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as pool:
        checks=dict(pool.map(check,keys))
    images=collections.defaultdict(list)
    ids=collections.defaultdict(list)
    for row in rows:
        for l in row['links']:l.update(checks[l['url'],l['os']])
        if row['image'].get('pixel_hash'):images[row['image']['pixel_hash']].append(row['file'])
        if row.get('metadata',{}).get('id'):ids[str(row['metadata']['id']).casefold()].append(row['file'])
    for row in rows:
        dup=images.get(row['image'].get('pixel_hash'),[])
        if len(dup)>1:row['same_icon_as']=[x for x in dup if x!=row['file']]
        sameid=ids.get(str(row.get('metadata',{}).get('id','')).casefold(),[])
        if len(sameid)>1:row['duplicate_id_with']=[x for x in sameid if x!=row['file']]
        s=collections.Counter(l['state'] for l in row['links'])
        row['status']='has_verified_download' if s['direct']+s['store'] else 'unverified' if s['uncertain'] else 'no_usable_download'
    summary={'archives':len(rows),'unique_urls':len(keys),'links':dict(collections.Counter(l['state'] for row in rows for l in row['links'])),'app_status':dict(collections.Counter(r['status'] for r in rows)),'archive_issues':sum(bool(r['issues']) for r in rows),'image_duplicates':sum(len(v) for v in images.values() if len(v)>1),'duplicate_ids':sum(len(v) for v in ids.values() if len(v)>1)}
    report={'source_commit':os.popen('git rev-parse HEAD').read().strip(),'summary':summary,'apps':rows}
    out=pathlib.Path('backend/catalog-audit.json')
    out.write_text(json.dumps(report,indent=2,ensure_ascii=False)+'\n')
    print('AUDIT SUMMARY',json.dumps(summary))
    for r in rows:
        if r['issues'] or r['status']!='has_verified_download' or any(l['state'] not in ('direct','store') for l in r['links']) or r.get('same_icon_as') or r.get('duplicate_id_with'):
            print('AUDIT',r['file'],r['status'],json.dumps(r['issues']),json.dumps([(l['os'],l['state'],l['reason'],l['url']) for l in r['links'] if l['state'] not in ('direct','store')]),'same_icon',r.get('same_icon_as',[]),'duplicate_id',r.get('duplicate_id_with',[]))
    ,p.path):return result('broken','release webpage, not package')
        for attempt in range(2):
            try:
                _,final,h,b=get(url,65536,True)
                kind=signature(b)
                if kind=='html':
                    return result('broken','HTML webpage instead of package',final=final)
                ct=next((v for k,v in h.items() if k.lower()=='content-type'),'').lower()
                cd=next((v for k,v in h.items() if k.lower()=='content-disposition'),'')
                names=urllib.parse.unquote(urllib.parse.urlsplit(final).path+' '+p.path+' '+cd).lower()
                if 'text/html' in ct or 'application/json' in ct:return result('broken','non-package content type '+ct,final=final)
                allowed={'windows':{'pe','ole','zip','7z','rar'},'linux':{'deb','rpm','elf','gzip','bzip2','xz','zstd','zip','tar','7z'},'mac':{'pkg','zip','gzip','bzip2','xz','tar'},'android':{'zip'},'ios':set()}
                if kind in allowed.get(osname,set()):
                    if osname=='android' and not re.search(r'\.(apk|apks|xapk)(?:[ ?";/]|$)',names):return result('uncertain','ZIP not identified as APK',final=final)
                    return result('direct','package signature '+kind,final=final,content_type=ct)
                if osname=='mac' and re.search(r'\.dmg(?:[ ?";/]|$)',names) and ('application/' in ct or 'binary/' in ct) and len(b)>1024:
                    # Disk image UDIF signature is normally at the end; check suffix range separately.
                    try:
                        with host_locks[p.hostname]:
                            req=urllib.request.Request(url,headers={'User-Agent':UA,'Accept-Encoding':'identity','Range':'bytes=-512'})
                            with opener.open(req,timeout=12) as r:
                                tail=r.read(512)
                                if r.status==206 and tail.startswith(b'koly'):return result('direct','UDIF disk image footer',final=final)
                    except Exception:pass
                    return result('uncertain','DMG endpoint returned binary but footer not verified',final=final)
                if kind!='unknown':return result('broken','package signature '+kind+' incompatible with '+osname,final=final)
                return result('uncertain','unrecognized binary signature; '+ct,final=final)
            except urllib.error.HTTPError as e:
                if e.code in (404,410):return result('broken','HTTP '+str(e.code))
                if e.code in (400,401,403,405,416,429,451) or e.code>=500:
                    if attempt==0:time.sleep(0.3);continue
                    return result('uncertain','HTTP '+str(e.code))
                return result('uncertain','HTTP '+str(e.code))
            except Exception as e:
                if attempt==0:time.sleep(0.3);continue
                return result('uncertain',type(e).__name__+': '+str(e)[:180])
    def inspect(path):
        row={'file':path.name,'issues':[],'image':{},'links':[]}
        stem=path.stem
        try:
            with zipfile.ZipFile(path) as z:
                infos=z.infolist()
                if any(i.file_size>50*1024*1024 for i in infos) or sum(i.file_size for i in infos)>100*1024*1024:raise ValueError('oversized archive')
                if z.testzip() is not None:raise ValueError('CRC error')
                names=[i.filename for i in infos if not i.is_dir()]
                if len(set(names))!=len(names) or any('..' in pathlib.PurePosixPath(n).parts or n.startswith(('/','\\')) or '\\' in n for n in names):raise ValueError('unsafe archive paths')
                want=stem+'/'+stem+'.json'
                js=[n for n in names if n.lower().endswith('.json')]
                if want in names: jname=want
                elif len(js)==1:jname=js[0];row['issues'].append('noncanonical JSON path: '+jname)
                else:raise ValueError('missing or ambiguous metadata JSON')
                m=json.loads(z.read(jname))
                if not isinstance(m,dict):raise ValueError('metadata is not an object')
                row['metadata']={k:m.get(k) for k in ('id','name','category','publisher','version','released','icon','screenshots')}
                for k in ('id','name','category','publisher','version','description','released','users','size','icon','screenshots','installer'):
                    if k not in m or m[k] is None or m[k]=='':row['issues'].append('missing '+k)
                if m.get('category') not in ('Games','Productivity','Multimedia','System Utilities'):row['issues'].append('unexpected category')
                if m.get('icon')!='icon.png':row['issues'].append('noncanonical icon reference')
                icon=stem+'/icon.png'
                if icon not in names:
                    candidates=[n for n in names if pathlib.PurePosixPath(n).stem.lower()=='icon' and pathlib.PurePosixPath(n).suffix.lower() in ('.png','.jpg','.jpeg','.webp','.ico')]
                    if len(candidates)==1: icon=candidates[0];row['issues'].append('noncanonical icon path: '+icon)
                    else: icon=None;row['issues'].append('missing/ambiguous icon')
                if icon:
                    try:
                        data=z.read(icon)
                        if len(data)>MAX_IMAGE:raise ValueError('oversized image')
                        with Image.open(io.BytesIO(data)) as im:
                            fmt=im.format; im.verify()
                        with Image.open(io.BytesIO(data)) as im:
                            rgba=im.convert('RGBA');rgba.load()
                            w,h=rgba.size
                            sample=rgba.resize((32,32))
                            alpha=rgba.getchannel('A')
                            ext=alpha.getextrema()
                            row['image']={'path':icon,'format':fmt,'width':w,'height':h,'sha256':hashlib.sha256(data).hexdigest(),'pixel_hash':hashlib.sha256(sample.tobytes()).hexdigest(),'alpha':list(ext)}
                            if fmt!='PNG':row['issues'].append('icon not PNG')
                            if min(w,h)<64:row['issues'].append('low-resolution icon')
                            if max(w,h)>3*min(w,h):row['issues'].append('unusual icon aspect ratio')
                            if ext[1]==0:row['issues'].append('fully transparent icon')
                            if len(set(sample.getdata()))<3:row['issues'].append('blank or nearly solid icon')
                    except Exception as e:row['issues'].append('unreadable icon: '+str(e)[:100])
                installer=m.get('installer')
                if not isinstance(installer,dict):row['issues'].append('invalid installer mapping')
                else:
                    for osname,urls in installer.items():
                        if osname not in PLATFORMS:row['issues'].append('unexpected platform '+str(osname))
                        if isinstance(urls,str):urls=[urls]
                        if not isinstance(urls,list):row['issues'].append('invalid installer values '+str(osname));continue
                        for url in urls:
                            if isinstance(url,str) and url.strip():row['links'].append({'os':osname,'url':url})
                            else:row['issues'].append('empty or malformed installer '+str(osname))
                if not row['links']:row['issues'].append('no installer URLs')
        except Exception as e:row['issues'].append('archive error: '+str(e))
        return row
    paths=sorted(ROOT.glob('*.zip'),key=lambda p:p.name.casefold())
    rows=[inspect(p) for p in paths]
    keys=sorted({(l['url'],l['os']) for r in rows for l in r['links']})
    def check(key):
        url,osname=key
        if osname not in PLATFORMS:return key,result('broken','unknown platform')
        return key,classify(url,osname)
    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as pool:
        checks=dict(pool.map(check,keys))
    images=collections.defaultdict(list)
    ids=collections.defaultdict(list)
    for row in rows:
        for l in row['links']:l.update(checks[l['url'],l['os']])
        if row['image'].get('pixel_hash'):images[row['image']['pixel_hash']].append(row['file'])
        if row.get('metadata',{}).get('id'):ids[str(row['metadata']['id']).casefold()].append(row['file'])
    for row in rows:
        dup=images.get(row['image'].get('pixel_hash'),[])
        if len(dup)>1:row['same_icon_as']=[x for x in dup if x!=row['file']]
        sameid=ids.get(str(row.get('metadata',{}).get('id','')).casefold(),[])
        if len(sameid)>1:row['duplicate_id_with']=[x for x in sameid if x!=row['file']]
        s=collections.Counter(l['state'] for l in row['links'])
        row['status']='has_verified_download' if s['direct']+s['store'] else 'unverified' if s['uncertain'] else 'no_usable_download'
    summary={'archives':len(rows),'unique_urls':len(keys),'links':dict(collections.Counter(l['state'] for row in rows for l in row['links'])),'app_status':dict(collections.Counter(r['status'] for r in rows)),'archive_issues':sum(bool(r['issues']) for r in rows),'image_duplicates':sum(len(v) for v in images.values() if len(v)>1),'duplicate_ids':sum(len(v) for v in ids.values() if len(v)>1)}
    report={'source_commit':os.popen('git rev-parse HEAD').read().strip(),'summary':summary,'apps':rows}
    out=pathlib.Path('backend/catalog-audit.json')
    out.write_text(json.dumps(report,indent=2,ensure_ascii=False)+'\n')
    print('AUDIT SUMMARY',json.dumps(summary))
    for r in rows:
        if r['issues'] or r['status']!='has_verified_download' or any(l['state'] not in ('direct','store') for l in r['links']) or r.get('same_icon_as') or r.get('duplicate_id_with'):
            print('AUDIT',r['file'],r['status'],json.dumps(r['issues']),json.dumps([(l['os'],l['state'],l['reason'],l['url']) for l in r['links'] if l['state'] not in ('direct','store')]),'same_icon',r.get('same_icon_as',[]),'duplicate_id',r.get('duplicate_id_with',[]))
    
