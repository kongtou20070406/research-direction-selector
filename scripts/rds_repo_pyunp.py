"""Python AST unpacking & auth-header assignment analyzer (stdlib only; companion to rds_repo_pysec)."""
from __future__ import annotations
import ast,bisect,sys
from pathlib import Path;sys.dont_write_bytecode=True
if(_HERE:=str(Path(__file__).resolve().parent))not in sys.path:sys.path.insert(0,_HERE)
import rds_repo_scrub as _sc
_isa,_env_set,_env_mut,_env_with,_env_pop,_merge_ev=isinstance,_sc._env_set,_sc._env_mut,_sc._env_with,_sc._env_pop,_sc._merge_ev
_bl,_aks,_N,_T,_L,_S,_I,_BO,_NE,_SUB,_AT,_ic=bisect.bisect_left,_sc._AUTH_KEY_RE.search,ast.Name,ast.Tuple,ast.List,ast.Starred,ast.IfExp,ast.BoolOp,ast.NamedExpr,ast.Subscript,ast.AST,ast.iter_child_nodes
_NUM_OPS=(ast.Add,ast.Sub,ast.Mult,ast.FloorDiv,ast.Mod)
def num_bin(op,a,b):
 if not(_isa(a,(int,float))and _isa(b,(int,float)))or(_isa(op,(ast.FloorDiv,ast.Mod))and b==0):return None,False
 if(_isa(a,int)and _isa(b,int)and((_isa(op,ast.Mult)and a and b and a.bit_length()+b.bit_length()>60)or(not _isa(op,ast.Mult)and max(a.bit_length(),b.bit_length())>60)))or((_isa(a,int)and a.bit_length()>1000)or(_isa(b,int)and b.bit_length()>1000)):return None,True
 try:r=(a+b)if _isa(op,ast.Add)else((a-b)if _isa(op,ast.Sub)else((a*b)if _isa(op,ast.Mult)else((a//b)if _isa(op,ast.FloorDiv)else(a%b))))
 except(OverflowError,ZeroDivisionError):return None,True
 return(r,False)if(_isa(a,int)and _isa(b,int))or(r==r and abs(r)<1e18)else(None,True)
_cmp_op=lambda op,a,b:(a==b)if _isa(op,ast.Eq)else((a!=b)if _isa(op,ast.NotEq)else((((a is b)if _isa(op,ast.Is)else(a is not b))if(type(a)is not type(b)or a is None or _isa(a,bool))else None)if _isa(op,(ast.Is,ast.IsNot))else((((a<b)if _isa(op,ast.Lt)else((a<=b)if _isa(op,ast.LtE)else((a>b)if _isa(op,ast.Gt)else(a>=b))))if((_isa(a,(int,float))and _isa(b,(int,float)))or(type(a)is type(b)and _isa(a,(str,bytes))))else None)if _isa(op,(ast.Lt,ast.LtE,ast.Gt,ast.GtE))else((((a in b)if _isa(op,ast.In)else(a not in b))if((type(a)is type(b)and _isa(a,(str,bytes)))or(_isa(b,bytes)and _isa(a,int)and 0<=a<=255)or _isa(b,(tuple,list)))else None)if _isa(op,(ast.In,ast.NotIn))else None))))
def eval_cmp(nd,nid,cs_,cb_,cn_,tv_,nn_,in_,im_,cmp_d,cmp_ok,hn_):
 bud=[256]
 def _cv(x,d=0):
  while _isa(x,_NE)and d<8:x,d=x.value,d+1
  ix=id(x)
  if ix in cs_ or ix in cb_ or ix in cn_:return True,(cs_[ix]if ix in cs_ else(cb_[ix]if ix in cb_ else cn_[ix]))
  if(_isa(x,ast.Constant)and x.value is None)or(_isa(x,ast.UnaryOp)and _isa(x.op,ast.Not)and ix in tv_):return True,(None if _isa(x,ast.Constant)else tv_[ix])
  if _isa(x,ast.UnaryOp)and _isa(x.op,(ast.UAdd,ast.USub))and d<8 and bud[0]>0:bud[0]-=1;ok,v=_cv(x.operand,d+1);return(True,(-v if _isa(x.op,ast.USub)else+v))if(ok and _isa(v,(int,float)))else(False,None)
  if _isa(x,ast.BinOp)and _isa(x.op,_NUM_OPS)and d<8 and bud[0]>0:
   bud[0]-=1;ol,vl=_cv(x.left,d+1);or_,vr=_cv(x.right,d+1)
   if ol and or_ and _isa(vl,(int,float))and _isa(vr,(int,float)):nv_,_=num_bin(x.op,vl,vr);return(True,nv_)if nv_ is not None else(False,None)
   if ol and or_ and _isa(x.op,ast.Add)and type(vl)is type(vr)and _isa(vl,(str,bytes))and len(vl)+len(vr)<=4096:return True,vl+vr
  if _isa(x,(_T,_L))and d<8 and len(x.elts)<=64 and bud[0]>0:bud[0]-=len(x.elts)+1;xs_=[_cv(e,d+1)for e in x.elts];return(True,(tuple(v for _,v in xs_)if _isa(x,_T)else[v for _,v in xs_]))if all(ok for ok,_ in xs_)else(False,None)
  return False,None
 pv,ak=_cv(nd.left),True
 for i_,(op_,cp_)in enumerate(zip(nd.ops,nd.comparators)):
  cv_=_cv(cp_);r_=_cmp_op(op_,pv[1],cv_[1])if(pv[0]and cv_[0])else None
  if r_ is False:cmp_d.update(id(x_)for x_ in nd.comparators[i_+1:]);tv_[nid]=False;(cmp_ok.add(nid)if ak else None);((cn_.__setitem__(nid,False),nn_.add(nid),in_.add(nid),im_.__setitem__(nid,0))if nid not in hn_ else None);return
  if r_ is not True:ak=False
  pv=cv_
 if ak and nd.ops:tv_[nid]=True;cmp_ok.add(nid);((cn_.__setitem__(nid,True),nn_.add(nid),in_.add(nid),im_.__setitem__(nid,1))if nid not in hn_ else None)
def dead_ids(tree,tv_,cd=()):
 dead,stk=set(),[(tree,False)]
 while stk:
  nd_,dd_=stk.pop()
  if dd_ or id(nd_)in cd:dead.add(id(nd_));stk.extend((c_,True)for c_ in _ic(nd_));continue
  if _isa(nd_,_I)and(tv:=tv_.get(id(nd_.test)))is not None:stk.extend(((nd_.test,False),(nd_.body,tv is False),(nd_.orelse,tv is True)))
  elif _isa(nd_,ast.If)and(tv:=tv_.get(id(nd_.test)))is not None:stk.extend([(nd_.test,False),*((c_,tv is False)for c_ in nd_.body),*((c_,tv is True)for c_ in nd_.orelse)])
  elif _isa(nd_,_BO):
   ia,kl=_isa(nd_.op,ast.And),False
   for v_ in nd_.values:stk.append((v_,kl));kl=kl or((tv:=tv_.get(id(v_)))is False and ia)or(tv is True and not ia)
  else:stk.extend((c_,False)for c_ in _ic(nd_))
 return dead
def _tgt_names(t):
 out,st= [],[t]
 while st:
  if _isa(x:=st.pop(),_N):out.append(x.id)
  elif _isa(x,(_T,_L,_S)):st.extend(x.elts if not _isa(x,_S)else(x.value,))
 return out
def ne_tgts(v,hn,tc):
 if id(v)not in hn:return frozenset()
 if(vid:=id(v))not in tc:
  out,q=set(),[v]
  while q:
   if id(u:=q.pop())in hn:(_isa(u,_NE)and _isa(u.target,_N)and out.add(u.target.id));q.extend(_ic(u))
  tc[vid]=frozenset(out)
 return tc[vid]
def scan_auth_assigns(order,ctx):
 is_c,mn,tn,cm,hn=ctx["is_c"],ctx["mix_n"],ctx["tup_n"],ctx["ch_map"],ctx["has_ne"]
 _runs,_btv,_ane,_bck=ctx["runs"],ctx["btv"],ctx["apply_ne"],ctx["bo_ck"]
 _th,_nfa,_siv,hvs=ctx["trunc_hit"],ctx["nfa_hit"],ctx["span_iv"],ctx["hit_ivs"]
 it,rt=ctx["is_test"],ctx["redact_trunc"]
 chk_a,ak_c,rhs_c,sub_c,sub_done,pb_c,flat_v,eq_c,sn_c,nt_c,tm,tb= {},{},{},{},set(),{},{},{},{},{},{},[4096]
 _lm_v=lambda v:(("N",v.id)if _isa(v,_N)else(("~N",v.operand.id)if(_isa(v,ast.UnaryOp)and _isa(v.op,ast.Not)and _isa(v.operand,_N))else id(v)))if _isa(v,_AT)else v
 _lm_key=lambda d:frozenset((k,_lm_v(v))for k,v in d.items())if d else()
 _ne_tgts=lambda v:ne_tgts(v,hn,nt_c)
 _run_fx=lambda it_,ev:((None if(_isa(it_[2],_N)and it_[2].id==it_[1])else(_env_mut(ev,it_[1],tv_)if(tv_:=_btv(it_[2],ev))is not None else _env_pop(ev,it_[1])))if(_isa(it_,tuple)and it_[0] =="BIND")else _ane(it_,ev))
 def _ake(nd,iev=None):
  if not(is_c.get(id(nd))or id(nd)in mn):return[],False
  if(ak_k:= (id(nd),frozenset(iev.items())if iev else()))not in ak_c:brs,tr,ts=_runs(nd,iev);out,seen= [],set();[seen.add(fk)or out.append(ev)for rs,_,ev,full_ok in brs if full_ok and rs and rs[0][3]in("s","b")and _sc._is_auth_key("".join(rs[0][0]))and(fk:=frozenset(ev.items()))not in seen];bs_k= ["".join(ch)for rs,_,_,_ in brs for ch,_,_,ct in rs if ct in("s","b")] +ts;ak_c[ak_k] = (out,tr and(any("authorization" in s.lower()or("%" in s and "authorization" in _sc._unquote_mapped(s)[0].lower())for s in bs_k)or _nfa(nd,"key")))
  return ak_c[ak_k]
 _ate=lambda t:(([{}],False)if((_isa(t,_N)and _aks(t.id))or(_isa(t,ast.Attribute)and _aks(t.attr)))else(_ake(t.slice)if _isa(t,_SUB)else([],False)))
 ha,hs=set(),set()
 for nd in order:
  if(ae_:=_ate(nd))[0]or ae_[1]:ha.add(id(nd));(hs.add(id(nd))if _isa(nd,_SUB)else None)
  elif _isa(nd,(_T,_L)):(ha.add(id(nd))if any(id(e)in ha for e in nd.elts)else None);(hs.add(id(nd))if any(id(e)in hs for e in nd.elts)else None)
  elif _isa(nd,_S):(ha.add(id(nd))if id(nd.value)in ha else None);(hs.add(id(nd))if id(nd.value)in hs else None)
 def _st_key(stail):
  ks= []
  while stail is not None:
   if len(stail) ==4:ks.append(("B",stail[1],id(stail[2])));stail=stail[3]
   else:ks.append((id(stail[0]),stail[3],stail[4]));stail=stail[7]
  return tuple(ks)
 def _apply_tail(stail,ev_e):
  while stail is not None:
   if len(stail) ==4:_,nm_,vn_,stail=stail;(None if(_isa(vn_,_N)and vn_.id==nm_)else(_env_mut(ev_e,nm_,tv_)if(tv_:=_btv(vn_,ev_e))is not None else _env_pop(ev_e,nm_)));continue
   ve_,fx_,np_,ia_,ib_,exp_ev_,end_ev_,stail=stail
   if ev_e==exp_ev_:ev_e.clear();ev_e.update(end_ev_);continue
   idx_p,path=ia_,[]
   while idx_p<ib_:
    mk= (id(ve_),idx_p,ib_,frozenset(ev_e.items()))
    if mk in tm:ev_e.clear();ev_e.update(tm[mk]);break
    if tb[0] <=0:ev_e.clear();return
    tb[0] -=1;path.append(mk);q_=np_[idx_p]
    if q_ in fx_:[_run_fx(fi_,ev_e)for fi_ in fx_[q_]]
    if q_<len(ve_)and id(ve_[q_])in hn:_ane(ve_[q_],ev_e)
    idx_p+=1
   if path:fin_ev=dict(ev_e);[tm.__setitem__(mk,fin_ev)for mk in path]
 def _apply_lmod(ev_e,lmod,lclr):
  if lclr:ev_e.clear();return
  if not lmod:return
  ev_pre=dict(ev_e)
  for k_,v_ in lmod.items():
   if _isa(v_,_N)and v_.id==k_:continue
   rv_=_btv(v_,ev_pre)if _isa(v_,_AT)else v_
   _env_pop(ev_e,k_)if rv_ is None else _env_mut(ev_e,k_,rv_)
 def _chka(snodes,vnd,k_envs=None,ssl=None,kt=False,bev=None,stl=None,lmod=None,lclr=False,lmk=()):
  if ssl is not None:
   rk=(id(vnd),frozenset(bev.items())if bev else())
   if rk not in rhs_c:brs,tr,ts=_runs(vnd,bev);rhs_c[rk]=([(bi,ev_v,rs[0][1])for bi,(rs,lok,ev_v,_)in enumerate(brs)if lok and rs and rs[0][3]in("s","b")and _sc._buf_has_secret(["Authorization: ",*rs[0][0]],is_test=it)],tr,_th(vnd,True,brs,ts)if tr else False)
   sc_k=(rk,_st_key(stl),lclr,()if lclr else lmk)
   if sc_k not in sub_c:bm_,tr,th=rhs_c[rk];sub_c[sc_k]=([(bi,(ev_e:=dict(ev_v),_apply_tail(stl,ev_e),_apply_lmod(ev_e,lmod,lclr))[0],nds_b)for bi,ev_v,nds_b in bm_],tr,th)
   matches,tr,th=sub_c[sc_k];hit=th;[(hit:=True,((sub_done.add((rk,bi)),hvs.update(_siv(s)for s in nds_b))if(rk,bi)not in sub_done else None))for bi,ev_v,nds_b in matches if(ke_s:=_ake(ssl,ev_v))[0]or(ke_s[1]and rt)]
   (hvs.add(_siv(vnd))if th else None);(hvs.update(_siv(s)for s in snodes if hasattr(s,"lineno"))if hit else None);return
  any_h,bev=False,bev or{}
  for ke in(([m for ke0 in(k_envs or())if(m:=_merge_ev(bev,ke0))is not None] + ([bev]if(kt and rt)else[]))if k_envs is not None else[bev]):
   if(ck:= (id(vnd),frozenset(ke.items())))not in chk_a:hit,(brs,tr,ts) =False,_runs(vnd,ke);[((hit:=True),hvs.update(_siv(s)for s in rs[0][1]))for rs,lok,_,_ in brs if lok and rs and rs[0][3]in("s","b")and _sc._buf_has_secret(["Authorization: ",*rs[0][0]],is_test=it)];(((hit:=True),hvs.add(_siv(vnd)))if(tr and _th(vnd,True,brs,ts))else None);chk_a[ck] =hit
   any_h=any_h or chk_a[ck]
  if any_h:hvs.update(_siv(s)for s in snodes if hasattr(s,"lineno"))
 def _fve(v):
  if(vid:=id(v))not in flat_v:
   ve,q,sbr,fx= [],list(reversed(v.elts)),False,{}
   while q:
    if _isa(e:=q.pop(),tuple):fx.setdefault(len(ve),[]).append(("BIND",e[1],e[2]));continue
    if not _isa(e,_S):ve.append(e);continue
    ev,pre_fx,post_fx=e.value,[],[]
    while _isa(ev,_NE)or(_isa(ev,(_I,_BO))and len(cm.get(id(ev),())) ==1):
     if _isa(ev,_NE):(post_fx.append(("FX",ev.target.id,ev.value))if _isa(ev.target,_N)else None);ev=ev.value
     elif _isa(ev,_I):(pre_fx.append(ev.test)if id(ev.test)in hn else None);ev=cm[id(ev)][0]
     else:tgt=cm[id(ev)][0];pre_fx.extend(bv for bv in ev.values[:ev.values.index(tgt)]if id(bv)in hn);ev=tgt
    if _isa(ev,(_T,_L)):(fx.setdefault(len(ve),[]).extend(pre_fx)if pre_fx else None);q.extend(post_fx);q.extend(reversed(ev.elts))
    else:ve.append(e);sbr=sbr or(_isa(ev,(_I,_BO))and id(ev)in tn)
   flat_v[vid] = (ve,[i for i,e in enumerate(ve)if _isa(e,_S)],[i for i,e in enumerate(ve)if not _isa(e,_S)],sbr,fx,[i for i in range(len(ve) +1)if(i<len(ve)and id(ve[i])in hn)or(i in fx)])
  return flat_v[vid]
 def _fte(t):
  te,q= [],list(reversed(t.elts))
  while q:(q.extend(reversed(e.value.elts))if(_isa(e:=q.pop(),_S)and _isa(e.value,(_T,_L)))else te.append(e))
  return te
 def _ulhs(te_,ve_,pe_,clm,clr,*,st_tv=None,dst=False,ntg=None,mut=None):
  if clr[0]:return
  while _isa(ve_,_NE):ve_=ve_.value
  if _isa(ve_,_I)and(bt_:=_btv(ve_.test,pe_ or{}))is not None:ve_=ve_.body if bt_ else ve_.orelse
  _set=lambda k,v:((clm.__setitem__(k,v),(mut.__setitem__(0,True)if mut is not None else None))if(k not in clm or _lm_v(clm[k])!=_lm_v(v))else None)if(k in clm or len(clm)<32)else(clr.__setitem__(0,True),clm.clear(),(mut.__setitem__(0,True)if mut is not None else None))
  if _isa(te_,_N):tv_=st_tv if st_tv is not None else(True if(dst and _isa(ve_,_AT)and(is_c.get(id(ve_))=="s" or id(ve_)in mn))else(_btv(ve_,pe_ or{})if _isa(ve_,_AT)else None));_set(te_.id,ve_ if(tv_ is None and ntg is not None and st_tv is None and not dst and _isa(ve_,_AT)and id(ve_)not in hn and((not ntg)or(_isa(ve_,_N)and ve_.id not in ntg)or(_isa(ve_,ast.UnaryOp)and _isa(ve_.op,ast.Not)and _isa(ve_.operand,_N)and ve_.operand.id not in ntg)))else tv_)
  elif _isa(te_,_S):_ulhs(te_.value,None,pe_,clm,clr,st_tv=st_tv,mut=mut)
  elif _isa(te_,(_T,_L))and _isa(ve_,(_T,_L)):
   t_es,(v_es,v_st,_,_,_,_)=_fte(te_),_fve(ve_);t_st=[i for i,x in enumerate(t_es)if _isa(x,_S)]
   if not v_st and not t_st and len(t_es)==len(v_es):[_ulhs(a_,b_,pe_,clm,clr,ntg=ntg,mut=mut)for a_,b_ in zip(t_es,v_es)]
   elif not v_st and len(t_st)==1 and len(v_es)>=len(t_es)-1:k,tl=t_st[0],len(t_es)-1-t_st[0];[_ulhs(t_es[j],v_es[j],pe_,clm,clr,ntg=ntg,mut=mut)for j in range(k)];_ulhs(t_es[k],None,pe_,clm,clr,st_tv=(len(v_es)-tl>k),mut=mut);[_ulhs(t_es[k+1+j],v_es[len(v_es)-tl+j],pe_,clm,clr,ntg=ntg,mut=mut)for j in range(tl)]
   else:
    for nm_ in _tgt_names(te_):
     _set(nm_,None)
     if clr[0]:break
  else:
   for nm_ in _tgt_names(te_):
    _set(nm_,None)
    if clr[0]:break
   if id(te_)in hn:clr[0]=True;clm.clear();(mut.__setitem__(0,True)if mut is not None else None)
 def _pair_br(v,pev):
  if(pk:= (id(v),frozenset(pev.items())if pev else()))in pb_c:return pb_c[pk]
  if _isa(v,_I):
   ev0=dict(pev or{});bt=_btv(v.test,ev0)
   if bt is not None:_ane(v.test,ev0);res= ([(v.body if bt else v.orelse,ev0)],False)
   elif(ck:=_bck(v.test))is not None:res= ([(v.body,_env_with(ev0,ck[0],ck[1])),(v.orelse,_env_with(ev0,ck[0],not ck[1]))],False)
   else:_ane(v.test,ev0);res= ([(v.body,dict(ev0)),(v.orelse,dict(ev0))],False)
  else:
   ia,n_vs,cenv,out_p,tr_p=_isa(v.op,ast.And),len(v.values),dict(pev or{}),[],False
   for vi,x in enumerate(v.values):
    tv=_btv(x,cenv)
    if(tv is False and ia)or(tv is True and not ia):((out_p.append((x,dict(cenv)))if len(out_p) <32 else(tr_p:=True))if id(x)in tn else None);break
    if(ia and tv is True)or((not ia)and tv is False):((out_p.append((x,dict(cenv)))if len(out_p) <32 else(tr_p:=True))if(vi==n_vs-1 and id(x)in tn)else _ane(x,cenv))
    else:
     ck_x=_bck(x)if vi<n_vs-1 else None
     if id(x)in tn:
      if len(out_p) >=32:tr_p=True;break
      out_p.append((x,_env_with(cenv,ck_x[0],not ck_x[1]if ia else ck_x[1])if(ck_x and ck_x[0]not in cenv)else dict(cenv)))
     (_ane(x,cenv)if id(x)in hn else(_env_set(cenv,ck_x[0],ck_x[1]if ia else not ck_x[1])if(ck_x and ck_x[0]not in cenv)else None))
   res= (out_p,tr_p)
  pb_c[pk] =res;return res
 def _pair_assign(t0,v0,ilm=None,ilc=False,ilmk=()):
  if id(t0)not in ha:return
  st,b_cnt,p_tr,v0_nt= [(t0,v0,None,0,0,None,None,None,None,True,None,None,ilm,ilc,ilmk)],1,False,_ne_tgts(v0)
  while st:
   t,v,ve,lo,hi,va,vc,fx,ne_pos,exl,pev,stail,lmod,lclr,lmk=st.pop()
   if(ke_tr:=_ate(t))[0]or(ke_tr[1]and rt):(_chka([t],v,ke_tr[0],ssl=(t.slice if _isa(t,_SUB)else None),kt=ke_tr[1],bev=pev,stl=stail,lmod=lmod,lclr=lclr,lmk=lmk)if v is not None else None);continue
   while v is not None and _isa(v,_NE):stail= (("BIND",v.target.id,v.value,stail)if(id(t)in hs and _isa(v.target,_N))else stail);v=v.value
   if _isa(t,(_T,_L))and ve is None and _isa(v,(_I,_BO))and id(v)in tn:b_l,tr_b=_pair_br(v,pev);p_tr=p_tr or tr_b;[(st.append((t,bc,None,0,0,None,None,None,None,True,be,stail,lmod,lclr,lmk)),(b_cnt:=b_cnt+1))if b_cnt<32 else(p_tr:=True)for bc,be in b_l];continue
   if not _isa(t,(_T,_L))or(ve is None and not _isa(v,(_T,_L))):continue
   if ve is None:ve,va,vc,sbr,fx,ne_pos=_fve(v);p_tr=p_tr or sbr;lo,hi,i0,i1=0,len(ve),0,len(va)
   else:i0,i1=_bl(va,lo),_bl(va,hi)
   te=_fte(t);ti,m,nt,any_sub= [i for i,e in enumerate(te)if _isa(e,_S)],hi-lo,len(te),id(t)in hs
   np0,np1=_bl(ne_pos,lo),_bl(ne_pos,hi+ (1 if hi==len(ve)else 0))
   if np0<np1:
    if(sn_k:= (id(ve),np0,np1,frozenset(pev.items())if pev else()))not in sn_c:
     sn_p_,sn_pre_,sn_post_,cur_d= [],[],[],dict(pev or{})
     for ip_ in range(np0,np1):
      q=ne_pos[ip_]
      if q in fx:ev_c=dict(cur_d);[_run_fx(fi_,ev_c)for fi_ in fx[q]];(cur_d:=ev_c)if ev_c!=cur_d else None
      sn_p_.append(q);sn_pre_.append(cur_d)
      if q<hi and id(ve[q])in hn:ev_c=dict(cur_d);_ane(ve[q],ev_c);(cur_d:=ev_c)if ev_c!=cur_d else None
      sn_post_.append(cur_d)
     sn_c[sn_k] = (sn_p_,sn_pre_,sn_post_)
    sn_p,sn_pre,sn_post=sn_c[sn_k]
   else:sn_p,sn_pre,sn_post= [],[],[]
   _pev=lambda q:pev if not sn_p else(sn_pre[ix]if((ix:=_bl(sn_p,q)) <len(sn_p)and sn_p[ix] ==q)else(sn_post[ix-1]if ix>0 else pev))
   _post_ev=lambda q:(pev or{})if not sn_p else(sn_post[ix]if((ix:=_bl(sn_p,q)) <len(sn_p)and sn_p[ix] ==q)else(sn_post[ix-1]if ix>0 else(pev or{})))
   _tl=lambda q,e_:(ve,fx,ne_pos,ia,np1,_post_ev(q),sn_post[-1],stail)if(id(e_)in hs and np0<np1 and q+1<=hi and(ia:=_bl(ne_pos,q+1,np0,np1)) <np1)else stail
   clm,lm_clr,cmut,ck_= (dict(lmod)if(any_sub and lmod and not lclr)else({}if any_sub else None)),[lclr],[False],[lmk if(any_sub and lmod and not lclr)else()]
   _lm_s=lambda e_:(None,False,())if(id(e_)not in hs or not any_sub)else((None,True,())if lm_clr[0]else((ck_.__setitem__(0,_lm_key(clm)),cmut.__setitem__(0,False))if cmut[0]else None,(dict(clm)if clm else None),False,ck_[0])[1:])
   def _pe(e_,v_,ev_,tl_):
    if id(e_)in ha and v_ is not None:st.append((e_,v_,None,0,0,None,None,None,None,True,ev_,tl_,*_lm_s(e_)))
    if any_sub:_ulhs(e_,v_,ev_,clm,lm_clr,ntg=v0_nt,mut=cmut)
   if i0==i1 and not ti and nt==m:[_pe(e,ve[lo+j],_pev(lo+j),_tl(lo+j,e))for j,e in enumerate(te)]
   elif i0==i1 and len(ti) ==1 and m>=nt-1:
    k,tl=ti[0],nt-1-ti[0];[_pe(te[j],ve[lo+j],_pev(lo+j),_tl(lo+j,te[j]))for j in range(k)]
    if lo+k<hi-tl and id(te[k].value)in ha:st.append((te[k].value,None,ve,lo+k,hi-tl,va,vc,fx,ne_pos,True,_pev(lo+k),_tl(hi-tl-1,te[k].value),*_lm_s(te[k].value)))
    if any_sub:_ulhs(te[k],None,_pev(lo+k),clm,lm_clr,st_tv=(hi-tl>lo+k),mut=cmut)
    [_pe(te[k+1+j],ve[hi-tl+j],_pev(hi-tl+j),_tl(hi-tl+j,te[k+1+j]))for j in range(tl)]
   elif i0!=i1 and not ti and exl and m- (i1-i0) ==nt:[_pe(e,ve[qi],_pev(qi),_tl(qi,e))for j,e in enumerate(te)for qi in(vc[lo-i0+j],)]
   elif i0!=i1 and not ti and exl and(n_st:=i1-i0) >0 and(rem:=nt- (m-n_st)) >0 and rem % n_st==0 and all(_isa(ve[si].value,_N)for si in va[i0:i1])and len({ve[si].value.id for si in va[i0:i1]}) ==1:
    if(ek:= (id(ve),lo,hi,nt))not in eq_c:em,tj,s_len= {},0,rem // n_st;[(tj:=tj+s_len)if _isa(ve[qi],_S)else(em.__setitem__(tj,qi),(tj:=tj+1))for qi in range(lo,hi)];eq_c[ek] =em
    [_pe(e,ve[qi]if(qi:=eq_c[ek].get(j))is not None else None,_pev(qi)if qi is not None else pev,_tl(qi,e)if qi is not None else stail)for j,e in enumerate(te)]
   elif i0!=i1 and len(ti) <=1 and(ti or m- (i1-i0) <nt):
    r0,r1,k,tl=va[i0] -lo,hi-1-va[i1-1],(ti[0]if ti else nt),((nt-1-ti[0])if ti else nt);p,s=min(r0,k),min(r1,tl)
    [_pe(te[j],ve[lo+j],_pev(lo+j),_tl(lo+j,te[j]))for j in range(p)]
    if any_sub:[_ulhs(te[j],None,pev,clm,lm_clr,mut=cmut)for j in range(p,nt-s)]
    if ti and id(te[k].value)in ha and(slo:=lo+min(k,r0)) < (shi:=hi-min(tl,r1)):st.append((te[k].value,None,ve,slo,shi,va,vc,fx,ne_pos,exl and k<=r0 and tl<=r1,_pev(slo),_tl(shi-1,te[k].value),*_lm_s(te[k].value)))
    [_pe(te[nt-s+j],ve[hi-s+j],_pev(hi-s+j),_tl(hi-s+j,te[nt-s+j]))for j in range(s)]
  if p_tr and _th(v0,True):hvs.add(_siv(t0));hvs.add(_siv(v0))
 dead,btv_c=ctx.get("dead")or set(),ctx.get("btv_c")
 for nd in order:
  if id(nd)in dead:continue
  if _isa(nd,ast.Assign):
   (btv_c.clear()if btv_c is not None else None)
   if len(nd.targets) >1 and any(id(t)in hs for t in nd.targets):
    alm,aclr,amut,almk,has_direct_sub,v_nt= {},[False],[False],[()],any(_isa(ot,_SUB)for ot in nd.targets),_ne_tgts(nd.value)
    for t in nd.targets:
     if amut[0]:almk[0]=()if aclr[0]else _lm_key(alm);amut[0]=False
     _pair_assign(t,nd.value,alm if(alm and not aclr[0])else None,aclr[0],almk[0]);_ulhs(t,nd.value,{},alm,aclr,dst=has_direct_sub,ntg=v_nt,mut=amut)
   else:[_pair_assign(t,nd.value)for t in nd.targets]
  elif(_isa(nd,(ast.AnnAssign,_NE))and nd.value is not None and((ke_tr:=_ate(nd.target))[0]or(ke_tr[1]and rt)))or(_isa(nd,ast.keyword)and nd.arg and _aks(nd.arg)and(ke_tr:= ([{}],False))):(btv_c.clear()if(btv_c is not None and len(btv_c)>512)else None);tgt=nd.target if hasattr(nd,"target")else nd;_chka([tgt],nd.value,ke_tr[0],ssl=(tgt.slice if _isa(tgt,_SUB)else None),kt=ke_tr[1])
  elif _isa(nd,ast.Dict)or(_isa(nd,(_T,_L))and len(nd.elts) ==2):(btv_c.clear()if(btv_c is not None and len(btv_c)>512)else None);[_chka([k],v,ke_tr[0],kt=ke_tr[1])for k,v in(zip(nd.keys,nd.values)if _isa(nd,ast.Dict)else[(nd.elts[0],nd.elts[1])])if k is not None and((ke_tr:=_ake(k))[0]or(ke_tr[1]and rt))]
  elif _isa(nd,ast.arguments):pos= [*nd.posonlyargs,*nd.args];[_chka([a],d)for a,d in(*zip(pos[len(pos) -len(nd.defaults):],nd.defaults),*zip(nd.kwonlyargs,nd.kw_defaults))if d is not None and _aks(a.arg)]
