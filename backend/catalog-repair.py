"""Repair the existing catalog using the completed audit. Never add new listings."""
import base64, collections, concurrent.futures, hashlib, html.parser, importlib.util, io, json, os, pathlib, re, subprocess, time, urllib.parse, urllib.request, zipfile
from PIL import Image, ImageOps
import cairosvg
spec=importlib.util.spec_from_file_location('catalog_audit',pathlib.Path(__file__).with_name('catalog-audit.py'))
audit=importlib.util.module_from_spec(spec); spec.loader.exec_module(audit)
report=json.loads(pathlib.Path('backend/catalog-audit.json').read_text())
root=pathlib.Path('.')
paths={p.name:p for p in root.glob('*.zip')}
assert len(paths)==report['summary']['archives'], 'Catalog changed since audit'
assert set(paths)=={r['file'] for r in report['apps']}, 'Catalog files changed since audit'
changed=subprocess.check_output(['git','diff','--name-only',report['source_commit'],'HEAD'],text=True).splitlines()
assert not any('/' not in n and n.lower().endswith('.zip') for n in changed), 'Catalog archives changed since audit'
verified={'direct','store','published_asset'}
# Explicit replacements verified from the repository's published release and publisher download documentation.
base='https://github.com/kilemattox51-hue/Nexus-Apps/releases/download/01-Nexus-Files-v1.0.0/'
replacements={
 'Nexus-Files.zip':{'windows':[base+'Nexus.Files_1.0.0_x64_en-US.msi',base+'Nexus.Files_1.0.0_x64-setup.exe'],'linux':[base+'Nexus.Files_1.0.0_amd64.AppImage',base+'Nexus.Files_1.0.0_amd64.deb',base+'Nexus.Files-1.0.0-1.x86_64.rpm'],'android':[base+'Nexus_Files_v1.0.0.apk']},
 'Google-Chrome-Beta.zip':{'windows':['https://dl.google.com/dl/chrome/install/beta/googlechromebetastandaloneenterprise64.msi'],'mac':['https://dl.google.com/dl/chrome/mac/universal/beta/GoogleChromeBeta-Enterprise.dmg']},
 'WindTerm.zip':{'windows':['https://github.com/kingToolbox/WindTerm/releases/download/2.7.0/WindTerm_2.7.0_Windows_Portable_x86_64.zip'],'linux':['https://github.com/kingToolbox/WindTerm/releases/download/2.7.0/WindTerm_2.7.0_Linux_Portable_x86_64.zip']}
}
raw='https://raw.githubusercontent.com/'
icons={
 'CurseForge.zip':['https://console-apps.overwolf.com/prod/apps/cchhcaiapeikjbdbpfplgmpobbcdkdaphclbmkbj/assets/c2738f03-c55f-4baa-aa13-9c670b76c3b3.png'],
 'File-Converter.zip':[raw+'Tichau/FileConverter/v2.2/Resources/Icons/ApplicationIcon.svg',raw+'Tichau/FileConverter/v2.2/Resources/Icons/ApplicationIcon-256x256.ico'],
 'MilkyTracker.zip':[raw+'milkytracker/MilkyTracker/v1.05.01/resources/pictures/carton.icns',raw+'milkytracker/MilkyTracker/v1.05.01/resources/pictures/carton.png'],
 'Rclone.zip':[raw+'rclone/rclone/v1.76.0/graphics/logo/logo_symbol/logo_symbol_color_512px.png'],
 'Technic-Launcher.zip':[raw+'TechnicPack/LauncherV3/master/src/main/resources/exe/icon.ico'],
 'Orion-Launcher.zip':[raw+'OrionBedrock/OrionLauncher/v0.5.0/packaging/linux/orionbe-launcher.svg'],
 'WinMerge.zip':[raw+'WinMerge/winmerge/v2.16.60.2/ShellExtension/Resources/WinMerge.ico',raw+'WinMerge/winmerge/v2.16.60.2/Src/res/LogoImages/WinMergeLogoSmall.png']
}
class PlayParser(html.parser.HTMLParser):
    def __init__(self):super().__init__();self.title='';self.canonical='';self.in_title=False;self.og_title='';self.og_url='';self.name=''
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if tag=='title':self.in_title=True
        if tag=='link' and a.get('rel')=='canonical':self.canonical=a.get('href','')
        if tag=='meta':
            if a.get('property')=='og:title':self.og_title=a.get('content','')
            if a.get('property')=='og:url':self.og_url=a.get('content','')
            if a.get('itemprop')=='name':self.name=a.get('content','')
    def handle_data(self,d):
        if self.in_title:self.title+=d
    def handle_endtag(self,tag):
        if tag=='title':self.in_title=False
def retry_play(url):
    pkg=urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get('id',[''])[0]
    if not re.fullmatch(r'[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+',pkg):return audit.result('broken','missing Play package ID')
    target='https://play.google.com/store/apps/details?'+urllib.parse.urlencode({'id':pkg,'hl':'en_US','gl':'US'})
    try:
        _,final,_,body=audit.get(target,3*1024*1024,False)
        p=PlayParser();p.feed(body.decode('utf-8','replace'))
        title=(p.og_title or p.name or p.title).strip()
        ids=[urllib.parse.parse_qs(urllib.parse.urlsplit(u).query).get('id',[''])[0] for u in (p.canonical,p.og_url)]
        if pkg in ids and title and not re.search(r'not found|not available|sign in|error|^google play$',title,re.I):
            return audit.result('store','official Google Play app metadata and package ID',app_title=title,final=final)
        return audit.result('uncertain','Google Play app identity not established after retry',final=final)
    except Exception as e:return audit.result('uncertain','Google Play retry: '+str(e)[:150])
def github_asset(url):
    p=urllib.parse.urlsplit(url)
    if p.hostname!='github.com':return None
    m=re.fullmatch(r'/([^/]+)/([^/]+)/releases/download/([^/]+)/([^/]+)',p.path)
    if not m:return None
    owner,repo,tag,name=map(urllib.parse.unquote,m.groups())
    target='https://api.github.com/repos/'+urllib.parse.quote(owner,safe='')+'/'+urllib.parse.quote(repo,safe='')+'/releases/tags/'+urllib.parse.quote(tag,safe='')
    try:
        # Token is only sent to GitHub's official API, never publisher URLs.
        headers={'User-Agent':'NexusCatalog/1.0','Accept':'application/vnd.github+json'}
        token=os.environ.get('GH_TOKEN')
        if token:headers['Authorization']='Bearer '+token
        with urllib.request.urlopen(urllib.request.Request(target,headers=headers),timeout=12) as r:
            release=json.loads(r.read(3*1024*1024))
        if release.get('draft') or release.get('tag_name')!=tag:return None
        for a in release.get('assets',[]):
            if a.get('name')==name and a.get('size',0)>0 and a.get('state','uploaded')=='uploaded' and urllib.parse.unquote(a.get('browser_download_url',''))==urllib.parse.unquote(url):
                return {'size':a['size'],'asset_id':a.get('id'),'release_tag':tag}
    except Exception as e:print('ASSET API',url,str(e)[:140])
    return None
def verify(osname,url,prior=None):
    if osname=='android' and urllib.parse.urlsplit(url).hostname=='play.google.com':
        r=retry_play(url)
        if r['state']=='store':return r
        return r
    # A GitHub DMG had already returned binary in the audit; corroborate it with the release asset manifest.
    if prior and prior.get('reason','').startswith('DMG endpoint returned binary') and osname=='mac':
        asset=github_asset(url)
        if asset:return audit.result('published_asset','binary response corroborated by exact publisher release asset',**asset)
    r=audit.classify(url,osname)
    if osname=='mac' and r['state']=='uncertain' and 'DMG endpoint returned binary' in r['reason']:
        asset=github_asset(url)
        if asset:return audit.result('published_asset','binary response corroborated by exact publisher release asset',**asset)
        # Some download servers ignore suffix ranges but accept an explicit final byte range.
        try:
            p=audit.safe_url(url)
            with audit.opener.open(urllib.request.Request(url,method='HEAD',headers={'User-Agent':audit.UA,'Accept-Encoding':'identity'}),timeout=12) as resp:
                n=int(resp.headers.get('Content-Length','0'))
            if n>512:
                with audit.opener.open(urllib.request.Request(url,headers={'User-Agent':audit.UA,'Accept-Encoding':'identity','Range':'bytes='+str(n-512)+'-'+str(n-1)}),timeout=12) as resp:
                    if resp.status==206 and resp.read(512).startswith(b'koly'):return audit.result('direct','UDIF disk image footer via explicit byte range')
        except Exception:pass
    return r
tasks={}
for row in report['apps']:
    for l in row['links']:
        if l['state']=='uncertain':tasks[(l['os'],l['url'])]=l
    for osname,urls in replacements.get(row['file'],{}).items():
        for u in urls:tasks[(osname,u)]=None
def work(item):
    (osname,url),prior=item
    return (osname,url),verify(osname,url,prior)
with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
    checked=dict(pool.map(work,tasks.items()))
# Guard against a widespread outage, rather than dropping a large share of the catalog.
assert report['summary']['app_status'].get('has_verified_download',0)>=len(paths)*0.75
def read_icon(data,source):
    if source.lower().endswith('.svg'):
        if re.search(br'<!DOCTYPE|<!ENTITY|(?:href|src)\s*=\s*["\'](?:https?:|file:|//)',data,re.I):raise ValueError('external SVG resources')
        data=cairosvg.svg2png(bytestring=data,output_width=512,output_height=512)
    with Image.open(io.BytesIO(data)) as im:
        im.load()
        if im.format=='ICO' and hasattr(im,'ico'):
            size=max(im.ico.sizes(),key=lambda v:v[0]*v[1]);im=im.ico.getimage(size)
        elif im.format=='ICNS' and hasattr(im,'icns'):
            try:
                size=max(im.icns.itersizes(),key=lambda v:v[0]*v[1]*v[2]);im=im.icns.getimage(size)
            except Exception:pass
        rgba=im.convert('RGBA')
    if rgba.getchannel('A').getextrema()[1]==0 or len(set(rgba.resize((32,32)).getdata()))<3:raise ValueError('blank icon')
    return rgba
def png_bytes(im):
    out=io.BytesIO();im.save(out,format='PNG',optimize=True);return out.getvalue()
def choose_icon(row,original):
    old=read_icon(original,row['image'].get('path','icon.png')) if original else None
    for u in icons.get(row['file'],[]):
        try:
            _,_,_,data=audit.get(u,8*1024*1024,False)
            im=read_icon(data,u)
            if min(im.size)<64:raise ValueError('replacement still low-resolution')
            if max(im.size)>3*min(im.size):raise ValueError('replacement is wordmark rather than icon')
            if old is not None and min(old.size)>=64 and max(old.size)<=3*min(old.size) and min(im.size)<min(old.size):continue
            return png_bytes(im),{'action':'publisher icon replaced','source':u,'size':list(im.size)}
        except Exception as e:print('ICON RETRY',row['file'],u,str(e)[:120])
    if old is None:raise ValueError('no usable original or official replacement icon')
    # Do not falsely claim enlarged pixels are higher-resolution source art.
    if max(old.size)>3*min(old.size):
        side=max(old.size);out=Image.new('RGBA',(side,side),(0,0,0,0));out.alpha_composite(old,((side-old.width)//2,(side-old.height)//2))
        return png_bytes(out),{'action':'padded original artwork without stretching','size':list(out.size),'source_resolution':list(old.size)}
    return png_bytes(old),{'action':'normalized PNG' if row['image'].get('format')!='PNG' or row['image'].get('path')!=row['file'][:-4]+'/icon.png' else 'preserved original icon','size':list(old.size),'low_resolution':min(old.size)<64}
def is_image(n):return pathlib.PurePosixPath(n).suffix.lower() in ('.png','.jpg','.jpeg','.webp','.gif','.bmp','.ico')
output=[]; removed=[]; staged={}
for row in report['apps']:
    name=row['file'];p=paths[name];stem=p.stem
    links=[]
    for l in row['links']:
        rec=dict(l)
        if l['state']=='uncertain':rec.update(checked[(l['os'],l['url'])])
        links.append(rec)
    for osname,urls in replacements.get(name,{}).items():
        for url in urls:
            if any(x['os']==osname and x['url']==url for x in links):continue
            links.append({'os':osname,'url':url,'replacement':True,**checked[(osname,url)]})
    good=[l for l in links if l['state'] in verified]
    bad=[l for l in links if l['state'] not in verified]
    if not good:
        removed.append({'file':name,'reason':'no verified usable installer or store listing','links':links,'issues':row['issues']});continue
    try:
        with zipfile.ZipFile(p) as z:
            assert z.testzip() is None
            members={n:z.read(n) for n in z.namelist() if not n.endswith('/')}
        jname=stem+'/'+stem+'.json'
        old_jname=jname if jname in members else next(n for n in members if n.lower().endswith('.json'))
        m=json.loads(members[old_jname])
        if not isinstance(m,dict):raise ValueError('invalid metadata')
        prior_install=m.get('installer')
        install={}
        for l in good:
            install.setdefault(l['os'],[])
            if l['url'] not in install[l['os']]:install[l['os']].append(l['url'])
        m['installer']={k:v[0] if len(v)==1 else v for k,v in install.items()}
        metadata_fixes=[]
        if name=='Nexus-Files.zip':
            m['category']='System Utilities';m['catalogGroup']='Nexus Apps';metadata_fixes.append('standardized category; retained Nexus group')
        if name=='Nexus-Snake.zip':
            m['name']='Nexus Snake';m['category']='Games';m['catalogGroup']='Nexus Apps'
            if not m.get('description'):m['description']='Snake game by Nexus Corporations.'
            metadata_fixes.append('corrected name, category and missing description')
        old_icon=row.get('image',{}).get('path')
        if not old_icon or old_icon not in members:
            ref=m.get('icon')
            if isinstance(ref,str) and stem+'/'+ref in members:old_icon=stem+'/'+ref
        icon_data=members.get(old_icon) if old_icon else None
        if row['issues'] or name in icons:
            new_icon,icon_change=choose_icon(row,icon_data)
        else:
            new_icon=icon_data
            icon_change={'action':'preserved original icon','size':[row['image']['width'],row['image']['height']]}
        if new_icon is None:raise ValueError('missing icon')
        m['icon']='icon.png'
        if old_jname!=jname:metadata_fixes.append('corrected metadata filename')
        if old_icon!=stem+'/icon.png':metadata_fixes.append('corrected icon path')
        # Retain required screenshot reference fields even if optional screenshot files are not shipped.
        # Validate every image actually packaged, remove corrupt optional images and their explicit references.
        removed_images=[]
        for n,data in list(members.items()):
            if n in (old_icon,old_jname) or not is_image(n):continue
            try:
                with Image.open(io.BytesIO(data)) as im:im.verify()
            except Exception:
                removed_images.append(n);del members[n]
        if removed_images and isinstance(m.get('screenshots'),list):
            m['screenshots']=[x for x in m['screenshots'] if stem+'/'+str(x) not in removed_images and str(x) not in removed_images]
        members.pop(old_jname,None)
        if old_icon:members.pop(old_icon,None)
        members[jname]=(json.dumps(m,indent=2,ensure_ascii=False)+'\n').encode()
        members[stem+'/icon.png']=new_icon
        # Preserve all other original files. Only rewrite archives with actual semantic/asset changes.
        with zipfile.ZipFile(p) as z:
            old_m=json.loads(z.read(old_jname));old_icon_data=z.read(old_icon) if old_icon else None
        needs_write=old_m!=m or old_jname!=jname or old_icon!=stem+'/icon.png' or old_icon_data!=new_icon or bool(removed_images)
        if needs_write:
            out=io.BytesIO()
            with zipfile.ZipFile(out,'w',compression=zipfile.ZIP_DEFLATED) as z:
                for n,data in sorted(members.items()):z.writestr(n,data)
            staged[name]=out.getvalue()
        output.append({'file':name,'changed':needs_write,'metadata_fixes':metadata_fixes,'image':icon_change,'removed_optional_images':removed_images,'retained_links':good,'removed_links':bad})
    except Exception as e:
        removed.append({'file':name,'reason':'archive could not be repaired safely: '+str(e),'links':links,'issues':row['issues']})
# Validate every staged archive and retained original before making changes.
assert len(removed)<max(5,len(paths)*0.10),'Unexpected number of removals: refusing to change catalog'
assert len(output)+len(removed)==len(paths)
assert not(set(staged)&{x['file'] for x in removed})
for row in output:
    name=row['file'];stem=paths[name].stem
    src=io.BytesIO(staged[name]) if name in staged else paths[name]
    with zipfile.ZipFile(src) as z:
        assert z.testzip() is None,name
        m=json.loads(z.read(stem+'/'+stem+'.json'))
        assert m['installer'] and m['icon']=='icon.png',name
        expected={(l['os'],l['url']) for l in row['retained_links']}
        actual={(k,u) for k,v in m['installer'].items() for u in ([v] if isinstance(v,str) else v)}
        assert actual==expected,(name,'installer mismatch')
        with Image.open(io.BytesIO(z.read(stem+'/icon.png'))) as im:
            assert im.format=='PNG',name;im.verify()
# Commit only after all checks pass. Removed archives are recoverable from the audit's original Git commit.
for name,data in staged.items():paths[name].write_bytes(data)
for row in removed:paths[row['file']].unlink()
summary={
 'before':len(paths),'after':len(output),'added':0,'removed':len(removed),'repaired_archives':len(staged),
 'retained_links':dict(collections.Counter(l['state'] for r in output for l in r['retained_links'])),
 'removed_links':sum(len(r['removed_links']) for r in output)+sum(len(r['links']) for r in removed),
 'publisher_icons_replaced':sum(r['image']['action']=='publisher icon replaced' for r in output),
 'icons_normalized_or_padded':sum(r['image']['action'] in ('normalized PNG','padded original artwork without stretching') for r in output),
 'low_resolution_icons_remaining':[r['file'] for r in output if r['image'].get('low_resolution')],
 'optional_corrupt_images_removed':sum(len(r['removed_optional_images']) for r in output),
 'archive_crc_json_png_validation':'all retained archives passed'
}
post={'audit_source_commit':report['source_commit'],'summary':summary,'removed_apps':removed,'apps':output,'limitations':['Package response and published-asset checks are not installation or launch tests.','Mobile store listings require the official platform store.','Optional screenshot references can be present without files, per catalog specification.','Existing icons were checked for file integrity, not independently visually authenticated for every app.']}
pathlib.Path('backend/catalog-repair-report.json').write_text(json.dumps(post,indent=2,ensure_ascii=False)+'\n')
print('REPAIR SUMMARY',json.dumps(summary))
for row in removed:print('REMOVED',row['file'],row['reason'])
for row in output:
    if row['changed']:print('REPAIRED',row['file'],'links',len(row['retained_links']),'removed',len(row['removed_links']),'image',row['image'],'metadata',row['metadata_fixes'])
