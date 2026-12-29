"""Draws the two bodies of "Where it hurts": body-*.glb (3D, one mesh per area), body-*-front/back.svg and regions-*.json.

    pip install numpy scipy scikit-image trimesh fast-simplification
    mkdir out && python build.py

The shapes are in sdf(), the areas and their names in label(). Put the .glb files in web/public/body and the others in medvault/body."""
import numpy as np, trimesh, fast_simplification, json, base64
from scipy.interpolate import PchipInterpolator as P
from skimage.measure import marching_cubes, find_contours
V=np.array
def smin(a,b,k):
    h=np.maximum(k-abs(a-b),0)/k; return np.minimum(a,b)-h*h*k*.25
def smax(a,b,k): return -smin(-a,-b,k)
def ell(p,c,r):
    q=p-V(c); k0=np.linalg.norm(q/V(r),axis=-1); k1=np.linalg.norm(q/V(r)**2,axis=-1)+1e-6
    return k0*(k0-1)/k1
def loft(p,A,B,prof,cap=None):
    A,B=V(A,float),V(B,float); L=np.linalg.norm(B-A); d=(B-A)/L
    ex=V([1.,0,0]) if abs(d[0])<.9 else V([0,1.,0])
    u=ex-ex@d*d; u/=np.linalg.norm(u); w=np.cross(d,u)
    q=p-A; s=q@d; t=np.clip(s/L,0,1); pr=V([list(r)+[0]*(5-len(r)) for r in prof],float)
    f=P(pr[:,0],pr[:,1:])(t); rx,rz,ox,oz=np.moveaxis(f,-1,0)
    x=q@u-ox; z=q@w-oz; o=s-t*L; rc=cap or np.minimum(rx,rz)
    k0=np.sqrt((x/rx)**2+(z/rz)**2+(o/rc)**2); k1=np.sqrt((x/rx**2)**2+(z/rz**2)**2+(o/rc**2)**2)+1e-6
    return k0*(k0-1)/k1
def cap(p,A,B,r0,r1): return loft(p,A,B,[(0,r0,r0),(1,r1,r1)])
S=lambda f:V([.158 if f else .182,1.448,-.012])
ANG=np.radians(19); D=V([np.sin(ANG),-np.cos(ANG),0]); U=V([np.cos(ANG),np.sin(ANG),0])
Z=V([0,0,1.])
def pts(f):
    s=S(f); E=s+D*.295; W=s+D*.55+Z*.022; return s,E,W
def sdf(p,f):
    p=p.copy(); p[...,0]=abs(p[...,0]); g=.84 if f else 1.
    T=[(.86,.150,.105,-.005),(.93,.180,.118,-.008),(1.0,.166,.112,-.002),(1.09,.126,.092,.004),(1.17,.126,.093,.003),(1.27,.142,.102,0),(1.36,.148,.098,-.005),(1.43,.130,.080,-.012),(1.48,.080,.060,-.015),(1.52,.048,.048,-.012)] if f else \
      [(.86,.140,.100,-.005),(.93,.163,.112,-.006),(1.0,.158,.108,0),(1.09,.146,.102,.004),(1.17,.152,.107,.003),(1.27,.170,.118,0),(1.36,.176,.115,-.006),(1.43,.155,.092,-.014),(1.48,.100,.070,-.017),(1.52,.060,.056,-.014)]
    L=1.52-.86
    d=loft(p,[0,.86,0],[0,1.52,0],[((y-.86)/L,a,b,0,-z) for y,a,b,z in T],.05)
    # NB frame for +y axis has w=-z
    d=smin(d,cap(p,[.03,1.525,-.02],[.15,1.462,-.018],.030*g,.034*g),.06)
    if f:
        d=smin(d,ell(p,[.072,1.292,.080],[.060,.060,.052]),.028)
        d=smin(d,ell(p,[.078,.905,-.062],[.090,.092,.076]),.05)
    else:
        d=smin(d,ell(p,[.080,1.335,.070],[.086,.058,.045]),.04)
        d=smin(d,ell(p,[.074,.905,-.060],[.082,.088,.068]),.05)
    d=smin(d,ell(p,[.085,1.37,-.080],[.058,.075,.028]),.05)
    d=smax(d,-cap(p,[0,1.03,-.128 if f else -.142],[0,1.40,-.128 if f else -.142],.024,.022),.05)
    d=smin(d,cap(p,[.012,1.468,.050 if not f else .040],[.140*(.9 if f else 1),1.482,.012],.008,.010),.03)
    # legs
    H,K,A=V([.088,.90,0]),V([.098,.49,.004]),V([.104,.085,-.018])
    q=1.04 if f else 1.
    th=loft(p,H,K,[(0,.088*q,.094*q),(.25,.084*q,.090*q,0,.006),(.6,.068*q,.074*q,0,.006),(.88,.052,.057,0,.002),(1,.051,.055,0,.004)])
    h=.93 if f else 1
    sh=loft(p,K,A,[(0,.051,.055,0,.004),(.14,.050*h,.053*h,0,-.004),(.34,.055*h,.060*h,.002,-.014),(.62,.042*h,.046*h,0,-.008),(.88,.030*h,.034*h),(1,.032*h,.036*h)])
    leg=smin(th,sh,.02); leg=smin(leg,ell(p,[.098,.492,.047],[.028,.034,.018]),.025)
    ft=loft(p,[.104,.036,-.050],[.116,.024,.118],[(0,.031,.036),(.4,.034,.034),(.75,.043,.026),(1,.046,.018)],.028)
    ft=smin(ft,cap(p,[.104,.088,-.012],[.112,.042,.070],.030,.020),.04)
    for x,z,l,r in[(.083,.128,.034,.0145),(.105,.130,.030,.0105),(.121,.126,.027,.010),(.136,.119,.024,.0095),(.150,.108,.021,.009)]:
        ft=smin(ft,cap(p,[x,.018,z],[x+.002,.012,z+l],r,r*.92),.008)
    leg=smin(leg,smin(ell(p,[.070,.092,-.014],[.012,.016,.014]),ell(p,[.138,.082,-.020],[.012,.016,.014]),.01),.02)
    leg=smin(leg,ft,.03); d=smin(d,leg,.045)
    # arms
    s,E,W=pts(f)
    ar=loft(p,s,E,[(0,.054*g,.058*g),(.22,.053*g,.058*g),(.5,.045*g,.052*g,0,.003),(.8,.038*g,.043*g),(1,.038*g,.038*g)])
    ar=smin(ar,loft(p,E,W,[(0,.038*g,.038*g),(.22,.044*g,.041*g),(.6,.034*g,.031*g),(1,.026*g,.020*g)]),.02)
    h=.91 if f else 1
    O=lambda a,b,c=0:W+D*a*h+U*b*h+Z*c
    m=loft(p,O(.0,0),O(.088,0),[(0,.026*g,.019*g),(.4,.036*h,.017*h),(1,.041*h,.0135*h)],.012)
    for b,l in[(.031,.070),(.0105,.079),(-.0105,.072),(-.031,.055)]:
        m=smin(m,cap(p,O(.092,b),O(.098+l,b*1.22,.008),.0095*h,.0078*h),.007)
    m=smin(m,cap(p,O(.022,.018,.004),O(.068,.050,.012),.016*h,.0125*h),.018)
    m=smin(m,cap(p,O(.068,.050,.012),O(.108,.064,.016),.0125*h,.0095*h),.006)
    d=smin(d,smin(ar,m,.02),.035)
    # neck, head
    n=.80 if f else 1.
    hd=ell(p,[0,1.690,-.008],[.074,.088,.094])
    hd=smin(hd,ell(p,[0,1.622,.026],[.050 if f else .055,.066,.060]),.05)
    hd=smin(hd,ell(p,[0,1.572,.062],[.016 if f else .022,.013,.014]),.03)
    hd=smin(hd,ell(p,[.044,1.648,.052],[.020,.018,.022]),.03)
    hd=smin(hd,cap(p,[.012,1.700,.078],[.044,1.700,.062],.008,.007),.02)
    hd=smax(hd,-ell(p,[.030,1.680,.096],[.019,.012,.018]),.016)
    hd=smin(hd,ell(p,[.030,1.680,.068],[.014,.0115,.0135]),.004)
    hd=smin(hd,cap(p,[0,1.690,.083],[0,1.652,.099],.006,.0095),.012)
    hd=smin(hd,ell(p,[.009,1.648,.090],[.008,.007,.009]),.008)
    hd=smin(hd,ell(p,[0,1.619,.083],[.021,.0055,.009]),.006); hd=smin(hd,ell(p,[0,1.608,.081],[.018,.006,.009]),.006)
    ear=ell(p,[.077,1.664,-.008],[.009,.030,.018]); ear=smax(ear,-ell(p,[.088,1.667,-.004],[.007,.019,.010]),.006)
    hd=smin(hd,ear,.006)
    nk=loft(p,[0,1.45,-.022],[0,1.635,-.012],[(0,.062*n,.060*n),(.5,.056*n,.058*n),(1,.055*n,.060*n)])
    d=smin(d,smin(hd,nk,.025),.05)
    d=smax(d,-ell(p,[0,1.062,.108 if f else .118],[.007,.010,.014]),.014)
    return smax(d,-p[...,1],.006)

NAMES={}
def reg(k,n): NAMES[k]=n; return k
def label(p,f):
    x,y,z=p; ax=abs(x); s='l' if x>=0 else 'r'
    side='Left' if x>=0 else 'Right'
    R=lambda k,n:reg(k+'_'+s,f'{side} {n}')
    if y>1.588-.35*z:
        if y>1.738+.10*z: return reg('crown','Top of head')
        if ax>.0655 and 1.630<y<1.700 and -.034<z<.016: return R('ear','ear')
        if z<-.012: return reg('head_back','Back of head')
        if y>1.700+.0*z: return reg('forehead','Forehead') if ax<.046 else R('temple','temple')
        if ax<.016 and y>1.630: return reg('nose','Nose')
        if y>1.664: return R('eye','eye') if ax<.054 else R('temple','temple')
        if y>1.630: return R('cheek','cheek')
        return reg('mouth','Mouth and chin') if ax<.032 else R('jaw','jaw')
    if y>1.505-.30*z and ax<.050+max(0,y-1.505+.30*z)*1.0: return reg('neck_front','Throat') if z>-.015 else reg('neck_back','Back of neck')
    k=.024 if f else 0
    if y>.62 and ax>np.interp(y,[.62,.9,1.17,1.32,1.37,1.52],[.25,.235,.207-k*.5,.187-k,.160-k*.9,.135-k]):
        o,E,W=pts(f); q=V([ax,y,z]); a=(q-o)@D; u=(q-o)@U
        zc=np.interp(a,[0,.295,.55],[-.012,-.012,.010]); fr=z>zc
        if a<.10: return R('shoulder_front','shoulder, front') if fr else R('shoulder_back','shoulder, back')
        if a<.245: return R('upperarm_front','upper arm, front') if fr else R('upperarm_back','upper arm, back')
        if a<.345: return R('elbow_front','inner elbow') if fr else R('elbow_back','elbow')
        if a<.515: return R('forearm_front','forearm, front') if fr else R('forearm_back','forearm, back')
        if a<.572: return R('wrist','wrist')
        h=.91 if f else 1; b=(a-.55)/h; u/=h
        if u>.043+max(0,.055-b)*.35 and b<.13: return R('thumb','thumb')
        if b>.099:
            return R('finger_index','index finger') if u>.0225 else R('finger_middle','middle finger') if u>0 else R('finger_ring','ring finger') if u>-.0225 else R('finger_little','little finger')
        return R('palm','palm') if z>.012 else R('hand_back','back of hand')
    front=z>0
    if ax>.128 and .80<y<1.012 and abs(z)<.075: return R('hip','hip')
    if front and ax<.034 and .78<y<.885: return reg('genital','Genital area')
    leg= y<.835+.80*max(ax-.034,0) if front else y<.822
    if leg:
        xc=np.interp(y,[.49,.9],[.098,.088])
        if y>.57: 
            if front and False: pass
            if ax<xc-.045 and abs(z)<.06: return R('thigh_inner','inner thigh')
            return R('thigh_front','thigh, front') if front else R('thigh_back','thigh, back')
        if y>.425: return R('knee_front','knee') if front else R('knee_back','back of knee')
        if y>.135: return R('shin','shin') if z>-.012 else R('calf','calf')
        if y>.070+max(0,z-.02)*.2 and z<.05: return R('ankle','ankle')
        if y<.0085: return R('sole','sole of foot')
        if z<-.030: return R('heel','heel')
        if z>.137-.35*max(0,ax-.115): return R('toe_big','big toe') if ax<.0965 else R('toes','smaller toes')
        return R('foot_top','top of foot')
    if front:
        if y>1.425: return R('collarbone','collarbone')
        if y>1.215: return reg('sternum','Breastbone') if ax<.022 else R('chest','breast and chest' if f else 'chest')
        c=ax<.056
        if y>1.118: return reg('epigastric','Upper middle abdomen') if c else R('hypochondriac','upper abdomen')
        if y>1.012: return reg('umbilical','Around the navel') if c else R('flank','side of abdomen')
        if c and y>.885: return reg('suprapubic','Lower middle abdomen')
        return R('iliac','lower abdomen and groin')
    sp=ax<.026
    if y>1.425: return reg('spine_upper','Upper spine') if sp else R('trapezius','top of shoulder')
    if y>1.275: return reg('spine_upper','Upper spine') if sp else R('scapula','shoulder blade')
    if y>1.135: return reg('spine_mid','Middle spine') if sp else R('back_mid','middle back')
    if y>1.012: return reg('spine_lower','Lower spine') if sp else R('back_lower','lower back')
    if ax<.036-(1.0-y)*.30 and y>.90: return reg('sacrum','Tailbone')
    return R('buttock','buttock')

def build(f):
    h=.0033; xs=np.arange(0,.52,h); ys=np.arange(-.02,1.81,h); zs=np.arange(-.17,.22,h)
    vol=np.empty((len(xs),len(ys),len(zs)),np.float32)
    for i in range(0,len(ys),30):
        yy=ys[i:i+30]; g=np.stack(np.meshgrid(xs,yy,zs,indexing='ij'),-1); vol[:,i:i+30]=sdf(g,f)
    vol=np.concatenate([vol[:0:-1],vol],0)
    v,t,_,_=marching_cubes(vol,0); v=v*h+V([-xs[-1],ys[0],zs[0]])
    m=trimesh.Trimesh(v,t); m=max(m.split(only_watertight=False),key=lambda a:len(a.faces))
    v,t=fast_simplification.simplify(m.vertices.astype(np.float32),m.faces,target_count=96000)
    v=v.astype(float)
    e=5e-4*4; N=np.stack([sdf(v+e*np.eye(3)[i],f)-sdf(v-e*np.eye(3)[i],f) for i in range(3)],-1); N/=np.linalg.norm(N,axis=1)[:,None]
    m=trimesh.Trimesh(v,t,process=False)
    if (np.einsum('ij,ij->i',m.face_normals,N[t[:,0]])).mean()<0: t=t[:,::-1]
    lab=[label(p,f) for p in v]; v=list(v); N=list(N); tris={}; mids={}; edges=[]
    def mid(a,b):
        k=(min(a,b),max(a,b))
        if k not in mids:
            a,b=k; lo,hi=0.,1.
            for _ in range(9):
                c=(lo+hi)/2
                if label(v[a]*(1-c)+v[b]*c,f)==lab[a]: lo=c
                else: hi=c
            c=min(max((lo+hi)/2,.02),.98); n=N[a]*(1-c)+N[b]*c
            v.append(v[a]*(1-c)+v[b]*c); N.append(n/np.linalg.norm(n)); mids[k]=len(v)-1
        return mids[k]
    ad=lambda l,*q:tris.setdefault(l,[]).append(q)
    for a,b,c in t.tolist():
        la,lb,lc=lab[a],lab[b],lab[c]
        if la==lb==lc: ad(la,a,b,c); continue
        if la!=lb and lb!=lc and la!=lc:
            ab,bc,ca=mid(a,b),mid(b,c),mid(c,a); v.append((v[ab]+v[bc]+v[ca])/3); n=N[a]+N[b]+N[c]; N.append(n/np.linalg.norm(n)); o=len(v)-1
            ad(la,a,ab,o);ad(la,a,o,ca);ad(lb,b,bc,o);ad(lb,b,o,ab);ad(lc,c,ca,o);ad(lc,c,o,bc); edges+=[(ab,o),(bc,o),(ca,o)]; continue
        while lab[b]!=lab[c]: a,b,c=b,c,a
        p,q=mid(a,b),mid(c,a); ad(lab[a],a,p,q); ad(lab[b],p,b,c); ad(lab[b],p,c,q); edges.append((p,q))
    sc=.935 if f else 1.
    return V(v)*sc,V(N),{k:V(x) for k,x in sorted(tris.items())},V(edges)

def svg(v,tr,back,path,title):
    W=.0012; sg=-1 if back else 1; x0,y1=-.55,1.82; w,h=int(1.1/W),int(1.86/W)
    zb=np.full((h,w),-9.); ib=np.full((h,w),-1); ks=list(tr)
    for i,k in enumerate(ks):
        for T in tr[k]:
            q=v[T]; X=(sg*q[:,0]-x0)/W; Y=(y1-q[:,1])/W; Zz=sg*q[:,2]
            a,b=int(max(X.min(),0)),int(X.max())+2; c,d=int(max(Y.min(),0)),int(Y.max())+2
            gx,gy=np.meshgrid(np.arange(a,b),np.arange(c,d)); D_=(X[1]-X[0])*(Y[2]-Y[0])-(X[2]-X[0])*(Y[1]-Y[0])
            if abs(D_)<1e-9: continue
            l1=((gx-X[0])*(Y[2]-Y[0])-(X[2]-X[0])*(gy-Y[0]))/D_; l2=((X[1]-X[0])*(gy-Y[0])-(gx-X[0])*(Y[1]-Y[0]))/D_
            zz=Zz[0]+l1*(Zz[1]-Zz[0])+l2*(Zz[2]-Zz[0]); ok=(l1>=-1e-6)&(l2>=-1e-6)&(l1+l2<=1+1e-6)&(zz>zb[c:d,a:b])
            zb[c:d,a:b][ok]=zz[ok]; ib[c:d,a:b][ok]=i
    from skimage.measure import approximate_polygon
    from scipy.ndimage import gaussian_filter
    o=[f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img"><title>{title}</title><style>path{{fill:#d9d3cc;stroke:#fff;stroke-width:2.5;stroke-linejoin:round;cursor:pointer}}path:hover,path.selected{{fill:#d3413a}}</style>']
    for i,k in enumerate(ks):
        M=ib==i
        if M.sum()<60: continue
        c=''.join('M'+'L'.join(f'{x:.0f} {y:.0f}' for y,x in approximate_polygon(q,.6)[:-1])+'Z' for q in find_contours(gaussian_filter(M.astype(float),.8),.5) if len(q)>25)
        if c:o.append(f'<path id="{k}" data-name="{NAMES[k]}" d="{c}"><title>{NAMES[k]}</title></path>')
    open(path,'w').write('\n'.join(o)+'</svg>'); return len(o)-1
b64=lambda a:base64.b64encode(a.tobytes()).decode()
if __name__=='__main__':
    out={}
    for f,n in((0,'male'),(1,'female')):
        NAMES.clear(); v,N,tr,ed=build(f); sc=trimesh.Scene(); pos=[];nor=[];idx=[];rs=[];off=0
        for k,T in tr.items():
            u,inv=np.unique(T,return_inverse=True); F=inv.reshape(T.shape)
            m=trimesh.Trimesh(v[u],F,vertex_normals=N[u],process=False,metadata={'region':k,'name':NAMES[k]})
            m.visual=trimesh.visual.TextureVisuals(material=trimesh.visual.material.PBRMaterial(name='skin',baseColorFactor=[217,211,204,255],metallicFactor=0,roughnessFactor=.8))
            sc.add_geometry(m,node_name=k,geom_name=k)
            pos.append(v[u]);nor.append(N[u]);idx.append(F+off);rs.append([k,NAMES[k],off,len(u),sum(map(len,idx[:-1]))*3,F.size]);off+=len(u)
        q=lambda a:np.round(np.concatenate(a)*16000).astype('<i2')
        out[n]=dict(pos=b64(q(pos)),nor=b64(np.round(np.concatenate(nor)*127).astype('i1')),idx=b64(np.concatenate(idx).astype('<u4')),reg=rs,edge=b64(np.round((v[ed]+N[ed]*.0006).reshape(-1,3)*16000).astype('<i2')))
        sc.export(f'out/body-{n}.glb',include_normals=True)
        c=[svg(v,tr,b,f'out/body-{n}-{"back" if b else "front"}.svg',f'{n.title()} body, {"back" if b else "front"}') for b in(0,1)]
        print(n,off,sum(len(t) for t in tr.values()),len(tr),v.min(0),v.max(0),'svg',c)
        json.dump([dict(id=r[0],name=r[1]) for r in rs],open(f'out/regions-{n}.json','w'),indent=1)
    open('models.js','w').write('// Body meshes: int16 positions (metres x 16000), int8 normals, uint32 triangles, regions [id,name,firstVertex,vertexCount,firstIndex,indexCount]\nwindow.BODY='+json.dumps(out)+';')
