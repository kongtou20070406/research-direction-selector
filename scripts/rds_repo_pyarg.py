"""Python AST argparse unused-flag control-flow analyzer (stdlib only; companion to rds_repo_pyast)."""
from __future__ import annotations
import ast,bisect,builtins as _bi,errno as _en,hashlib,re,sys;from collections import defaultdict as _dd;from pathlib import Path;sys.dont_write_bytecode=True
if(_HERE:=str(Path(__file__).resolve().parent))not in sys.path:sys.path.insert(0,_HERE)
import rds_repo_scrub as _sc
_LEG_RE,_PM,_KM,_GM=re.compile(r"\b(legacy|compat|compatibility|deprecated|no-?op|ignored|unused)\b",re.I),frozenset({"parse_args","parse_known_args","parse_intermixed_args","parse_known_intermixed_args"}),frozenset({"parse_known_args","parse_known_intermixed_args"}),frozenset({"add_argument_group","add_mutually_exclusive_group"})
_N,_At,_As,_AA,_Ca,_Co,_Ld,_St,_Fn,_AFn,_Cl,_Tu=ast.Name,ast.Attribute,ast.Assign,ast.AnnAssign,ast.Call,ast.Constant,ast.Load,ast.Store,ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef,ast.Tuple
_COMPS,_SCOPES,_BIND_N=(ast.ListComp,ast.SetComp,ast.DictComp,ast.GeneratorExp),(_Fn,_AFn,_Cl,ast.Lambda,ast.ListComp,ast.SetComp,ast.DictComp,ast.GeneratorExp),(ast.ExceptHandler,getattr(ast,"MatchAs",()),getattr(ast,"MatchStar",()),getattr(ast,"MatchMapping",()))
_LOOP_ST,_TRY_ST,_MATCH_ST,_MC_T,_MA,_MO=(ast.For,ast.AsyncFor,ast.While),(ast.Try,getattr(ast,"TryStar",())),getattr(ast,"Match",()),getattr(ast,"match_case",()),getattr(ast,"MatchAs",()),getattr(ast,"MatchOr",())
_isa,_iss,_ga,_ic,_put,_Wh,_Sr,_Im,_IF,_has_real_secret=isinstance,issubclass,getattr,ast.iter_child_nodes,(lambda d,k,v:d.__setitem__(k,v)),ast.While,ast.Starred,ast.Import,ast.ImportFrom,_sc.has_secret_raw
_BI_EXC,_EG_T={k:v for k,v in vars(_bi).items()if _isa(v,type)and _iss(v,BaseException)},tuple(v for k in("BaseExceptionGroup","ExceptionGroup")if _isa((v:=_ga(_bi,k,None)),type)and _iss(v,BaseException));_Z_EXC=frozenset(c for c in _BI_EXC.values()if not(_EG_T and _iss(c,_EG_T))and not(_iss(c,UnicodeError)and c is not UnicodeError))
_cap_id,_f,_disp_id,_bind_nm,_fn_param_names=(lambda s:s if len(s)<=80 else f"{s[:48]}...#{hashlib.sha256(s.encode('utf-8','replace')).hexdigest()[:8]}"),(lambda cd,p,ln,msg:{"code":cd,"path":p,"line":ln,"message":msg}),(lambda s:"<REDACTED_SECRET>" if _has_real_secret(s,is_test=False)else _cap_id(s)),(lambda n:_ga(n,"name",None)or _ga(n,"rest",None)),(lambda a:{x.arg for x in(*a.posonlyargs,*a.args,*a.kwonlyargs)}|({a.vararg.arg}if a.vararg else set())|({a.kwarg.arg}if a.kwarg else set()))
def _ead(call,text="",slns=None,lidx=None,ssrt=None,pfx=frozenset("-")):
 if any(kw.arg is None for kw in call.keywords)or any(not(_isa(a,_Co)and _isa(a.value,str))for a in call.args):return None
 kws={kw.arg:kw.value for kw in call.keywords if kw.arg};act,h_kw=kws.get("action"),kws.get("help")
 if(_isa(act,_Co)and _isa(act.value,str)and act.value in("help","version"))or(_isa(h_kw,_Co)and _isa(h_kw.value,str)and _LEG_RE.search(h_kw.value)):return None
 ropt,end_ln=[a.value for a in call.args if _isa(a,_Co)and _isa(a.value,str)],(_ga(call,"end_lineno",None)or call.lineno);lo,hi=_sc.phys_to_sp_bounds(text,call.lineno,end_ln,idx=lidx)if(slns and text)else(call.lineno,end_ln);isl=bool(slns)and((bisect.bisect_left(ssrt,lo)<bisect.bisect_right(ssrt,hi))if ssrt is not None else any(lo<=ln<=hi for ln in slns))
 if "dest" in kws:return((dest:=dk.value.strip()),(isl or any(_has_real_secret(s,is_test=False)for s in(*ropt,dest))))if(_isa(dk:=kws["dest"],_Co)and _isa(dk.value,str)and dk.value.strip())else None
 if not(onm:=[o for o in ropt if o and o[0]in pfx]):return None
 o0=next((o for o in onm if len(o)>1 and o[1]in pfx),onm[0]);return(dest:=o0.lstrip("".join(pfx)).replace("-","_")),(isl or any(_has_real_secret(s,is_test=False)for s in(*onm,dest)))
def _const_bool(e):
 inv=False
 while _isa(e,ast.UnaryOp)and _isa(e.op,ast.Not):inv,e=not inv,e.operand
 return((not bool(e.value))if inv else bool(e.value))if _isa(e,_Co)else None
_is_empty_iter,_w_pure,_is_nop,_is_pex=(lambda e:(_isa(e,(ast.Tuple,ast.List,ast.Set))and not e.elts)or(_isa(e,ast.Dict)and not e.keys)or(_isa(e,_Co)and _isa(e.value,(str,bytes))and not e.value)),(lambda st:len(st.items)==1 and(st.items[0].optional_vars is None or _isa(st.items[0].optional_vars,_N))and _pure_exit(st.body)),(lambda s:_isa(s,ast.Pass)or(_isa(s,ast.Expr)and _isa(s.value,_Co))),(lambda s:_isa(s,(ast.Break,ast.Continue))or(_isa(s,ast.Return)and(s.value is None or _isa(s.value,_Co))))
def _pure_exit(ss):
 stk=[iter(ss)]
 while stk:
  if(s_:=next(stk[-1],None))is None:stk.pop();continue
  if _is_nop(s_):continue
  if _is_pex(s_):return True
  if _isa(s_,ast.If)and(tv:=_const_bool(s_.test))is not None:stk.append(iter(s_.body if tv else s_.orelse))
  else:return False
 return False
def _os_cls(e,sh):
 if len(e.args)in(2,3)and not e.keywords:
  a0=e.args[0];ev=a0.value if(_isa(a0,_Co)and type(a0.value)is int)else(_ga(_en,a0.attr,None)if(_isa(a0,_At)and _isa(a0.value,_N)and a0.value.id=="errno" and "@errno" in sh and "errno" not in sh)else None)
  if type(ev)is int:
   try:return sc if(sc:=type(OSError(ev,"")))is not OSError else(OSError,1)
   except BaseException:return None
 return(OSError,1)
def _exc_cls(e,sh):
 if "*" in sh or e is None:return None
 if _isa(e,_N):return c if(e.id not in sh and(c:=_BI_EXC.get(e.id))in _Z_EXC)else None
 if not(_isa(e,_Ca)and _isa(e.func,_N))or e.func.id in sh or(c:=_BI_EXC.get(e.func.id))not in _Z_EXC:return None
 if not e.args and not e.keywords:return c
 return((OSError,1)if c is OSError else None)if(e.keywords or any(_isa(a,_Sr)for a in e.args))else(_os_cls(e,sh)if(c is OSError and len(e.args)>=2)else(None if(_iss(c,SyntaxError)and len(e.args)>=2)else c))
def _pure_try_body(ss,sh):
 stk=[[iter(ss),0,0]]
 def _uw():
  while stk:
   if stk.pop()[1]==2:stk[-1][2]=1;break
 while stk:
  if(s_:=next(stk[-1][0],None))is None:
   if(f:=stk.pop())[1]==3 and f[2]:_uw()
   continue
  if _is_nop(s_):continue
  if _is_pex(s_)or(_isa(s_,ast.Raise)and s_.cause is None and s_.exc is not None and(_isa(s_.exc,_N)or(_isa(s_.exc,_Ca)and not s_.exc.keywords and all(_isa(a,_Co)for a in s_.exc.args)))and _isa(_exc_cls(s_.exc,sh),type)):_uw();continue
  if _isa(s_,ast.If)and(tv:=_const_bool(s_.test))is not None:stk.append([iter(s_.body if tv else s_.orelse),1,0])
  elif _isa(s_,ast.Try)and not s_.handlers and not s_.orelse:stk.extend(([iter(s_.finalbody),3,0],[iter(s_.body),2,0]))
  else:return False
 return True
def _h_types(h,sh,is_s):
 if is_s or("*" in sh and h.type is not None):return None
 if h.type is None:return(BaseException,)
 if not(ns:=h.type.elts if _isa(h.type,_Tu)else(h.type,)):return()
 out=[c for x in ns if _isa(x,_N)and x.id not in sh and(c:=_BI_EXC.get(x.id))is not None and not(_EG_T and _iss(c,_EG_T))];return tuple(dict.fromkeys(out))if len(out)==len(ns)else None
_exc_match,_exc_consume=(lambda t,ht:False if ht==()else(True if(t is None or ht is None)else((_iss(t[0],ht)or any(_iss(x,t[0])for x in ht))if _isa(t,tuple)else _iss(t,ht)))),(lambda t,ht:False if(ht is None or ht==())else((BaseException in ht)if t is None else _iss(t[0]if _isa(t,tuple)else t,ht)))
def _is_irref(cs):
 if cs.guard is not None:return False
 q_=[cs.pattern]
 while q_:
  if _MA and _isa(u_:=q_.pop(),_MA):
   if u_.pattern is None:return True
   q_.append(u_.pattern)
  elif _MO and _isa(u_,_MO):q_.extend(u_.patterns)
 return False
def scan_unused_argparse(rel,text,fns,mod_bm,mod_bf,esec,lidx,ssrt,_sp_pos,helpers,notes=None):
 _ws,_tgt_names,_collect_bi,_nested_free=helpers[:4];fn_cls,conf,_mpt,_reach_ids,ex_sh=(helpers[4]if len(helpers)>4 else{}),[],(helpers[5]if len(helpers)>5 else None),helpers[6],(helpers[7]if len(helpers)>7 else frozenset())
 _gt= (ast.stmt,ast.ExceptHandler,*(_MC_T if _isa(_MC_T,tuple)else(_MC_T,)))
 for fn in fns:
  ci_=fn_cls.get(id(fn));cls_n,pfx_c,lp_c,um_c,uf_c= (ci_ if len(ci_) >=5 else(*ci_,None,None))if ci_ else("","",0,None,None);_md= (lambda a:("\x00"+a[lp_c:])if(len(a) >lp_c+2 and a.startswith(pfx_c)and a[lp_c:lp_c+2] =="__" and not a.endswith("__"))else a)if ci_ else(lambda a:a);_mi= (lambda a:("\x00"+a)if(a.startswith("__")and not a.endswith("__"))else _md(a))if ci_ else(lambda a:a);_tn=lambda t:(_mi(nm)for nm in _tgt_names(t));subs= [];snds=list(_ws(fn,subs))
  if not any(_isa(n,_Ca)and _isa(n.func,_At)and n.func.attr in _PM for n in snds):continue
  rids,rsb,rnd,stk=_reach_ids(fn.body),[],[],list(reversed(fn.body))
  while stk:
   if _isa(nd:=stk.pop(),_gt)and id(nd)not in rids:continue
   if _isa(nd,_SCOPES):rsb.append(nd);continue
   rnd.append(nd);stk.extend(reversed(list(_ic(nd))))
  fsh,fd,p_cs,tr_c,tr_b,ctp,sst,gp,sp,cp_,pp_,pm,dp_,sp_,bp_,dyn,hc_=({_mi(nm)for nm in _fn_param_names(fn.args)}|{_mi(n.name)for n in subs if _isa(n,(_Fn,_AFn,_Cl))}|{_mi(nm)for n in snds if _isa(n,_BIND_N)and _isa((nm:=_bind_nm(n)),str)}),[],[],set(),set(),set(),set(),{},{},{},set(),{},set(),set(),False,False,False;_reg_pfx=lambda call,tn:(dp_.add(tn)if(len(call.args)>=7 or any(_isa(a,_Sr)for a in call.args)or any(kw.arg is None for kw in call.keywords))else[(pm.setdefault(tn,frozenset(kw.value.value))if(_isa(kw.value,_Co)and _isa(kw.value.value,str)and kw.value.value)else dp_.add(tn))for kw in call.keywords if kw.arg=="prefix_chars"])
  for n in rnd:
   if _isa(n,(_As,_AA))and _isa(n.value,_Ca)and len(raw_ts:=(n.targets if _isa(n,_As)else[n.target]))==1 and _isa(tgt:=raw_ts[0],_N):
    fn_c,tn=n.value.func,_mi(tgt.id)
    if(_isa(fn_c,_N)and fn_c.id=="ArgumentParser")or(_isa(fn_c,_At)and fn_c.attr=="ArgumentParser"):(dp_.add(tn)if tn in sp_ else sp_.add(tn));ctp.add(tn);sst.add(id(tgt));_reg_pfx(n.value,tn)
    elif _isa(fn_c,_At)and fn_c.attr in _GM and _isa(fn_c.value,_N):(dp_.add(tn)if tn in sp_ else sp_.add(tn));gp[tn]=_mi(fn_c.value.id);tr_b.add(id(n.value));sst.add(id(tgt));_reg_pfx(n.value,tn)
    elif _isa(fn_c,_At)and fn_c.attr=="add_subparsers" and _isa(fn_c.value,_N):(dp_.add(tn)if tn in sp_ else sp_.add(tn));sp[tn]=_mi(fn_c.value.id);tr_b.add(id(n.value));sst.add(id(tgt))
    elif _isa(fn_c,_At)and fn_c.attr=="add_parser" and(par:=_mi(fn_c.value.id)if _isa(fn_c.value,_N)else(_mi(fn_c.value.func.value.id)if _isa(fn_c.value,_Ca)and _isa(fn_c.value.func,_At)and fn_c.value.func.attr=="add_subparsers" and _isa(fn_c.value.func.value,_N)else None)):(dp_.add(tn)if tn in sp_ else sp_.add(tn));cp_[tn]=sp.get(par,par);tr_b.add(id(n.value));sst.add(id(tgt));_reg_pfx(n.value,tn);(tr_b.add(id(fn_c.value))if _isa(fn_c.value,_Ca)else None)
  _groot_n,_gpfx=(lambda nm:(lambda c:([c:=gp.get(c,c)for _ in range(4)],c)[1])(nm)),(lambda nm:(lambda c:next((pm[c]for _ in range(5)if c in pm or((c:=gp.get(c,c))and False)),frozenset("-")))(nm));_groot,cp_,_ancs,pa_m,aid=(lambda call:_groot_n(_mi(call.func.value.id))if(_isa(call.func,_At)and _isa(call.func.value,_N))else None),{k:sp.get(v,v)for k,v in cp_.items()},(lambda nm:(lambda out,cur:([out.append(cur:=nxt)for _ in range(4)if(nxt:=cp_.get(cur))and nxt not in out],out)[1])([nm],nm)),{},{}
  for n in rnd:
   if _isa(n,_Ca)and _isa(n.func,_At)and n.func.attr in _PM:p_cs.append(n);((bp_:=True)if((po:=_groot(n))is None or len(n.args)>=2 or any(_isa(a,_Sr)for a in n.args)or any(kw.arg in("namespace",None)for kw in n.keywords))else pp_.add(po))
   if _isa(n,(_As,_AA))and _isa(n.value,_Ca)and _isa(n.value.func,_At)and n.value.func.attr in _PM:
    tr_c.add(id(n.value));ik,po_v,ts=n.value.func.attr in _KM,_groot(n.value),(n.targets if _isa(n,_As)else[n.target]);((bp_:=True)if(len(ts)>1 or po_v is None)else None)
    for t in ts:
     if _isa(t,_N):(bp_:=True)if ik else(_put(pa_m,id(n),(_mi(t.id),po_v))if po_v else None)
     elif _isa(n,_As)and _isa(t,_Tu)and t.elts and _isa(t.elts[0],_N):(bp_:=True)if(not ik or len(t.elts)!=2 or not _isa(t.elts[1],_N))else(_put(pa_m,id(n),(_mi(t.elts[0].id),po_v))if po_v else None)
     else:bp_=True
   if _isa(n,_Ca)and _isa(n.func,_At)and n.func.attr=="add_argument":po_a=_groot(n);pfx_a=_gpfx(_mi(n.func.value.id))if(_isa(n.func.value,_N)and po_a)else frozenset("-");(ex_:=_ead(n,text,esec,lidx,ssrt,pfx=pfx_a))and(_put(aid,id(n),len(fd)),fd.append((ex_[0],ex_[1],_sp_pos(n.lineno,n.col_offset),po_a)))
  if bp_ or not(pa_m and fd and pp_)or any(id(c)not in tr_c for c in p_cs):continue
  vv,vp,av,aav,sn,nv,rf,pf,ua_,rs,bsk,tfs,ehs,eha,sv_m,ml,lp_b,fn_b={},_dd(set),_dd(set),set(),set(),0,set(),set(),_dd(set),[],[],[],[],[],{},[],[64],[8];_ra=lambda fi,tr=True:(rf.add(fi),(rs[-1].append(fi)if(tr and rs)else None),([ua_[a].add(fi)for a in _ancs(fd[fi][3])]if(fi not in pf and fd[fi][3])else None))if fi not in rf else None;_dr,_de=(lambda b,ki,dst:[(dst.update(bl_[p_:]),_put(b[7][ki],id(bl_),ln_))for bl_ in rs[b[0]:]if(p_:=b[7][ki].get(id(bl_),0))<(ln_:=len(bl_))]),(lambda r0,em,ec,t_:((d_:=em.setdefault(t_,set())),(c_:=ec.setdefault(t_,{})),[(d_.update(bl_[p_:]),_put(c_,id(bl_),ln_))for bl_ in rs[r0:]if(p_:=c_.get(id(bl_),0))<(ln_:=len(bl_))]));_ov_t=lambda ov:next((frozenset().union(*(hi[6][t_][id(ov)]for t_ in hi[1]if t_ in hi[6]and id(ov)in hi[6][t_]))if hi is not ov else ov[1]for hi in reversed(eha)if hi is ov or hi[1]),ov[1])
  def _px(t_fs,xa=(),ur=True):
   if not t_fs:return
   if ehs and len(tfs)==ehs[-1][3]:e=ehs[-1];em,ec,el,ep,r0,ie=e[1],e[2],e[4],e[5],e[0],True
   elif tfs:tf=tfs[-1];em,ec,el,ep,r0,ie=tf[16],tf[17],tf[18],tf[19],tf[0],False
   else:return
   for t_,fs_,pr_ in t_fs:
    (_de(r0,em,ec,t_)if ur else em.setdefault(t_,set()));(em[t_].update(fs_)if fs_ else None);(em[t_].update(xa)if xa else None);el.append(t_);[(ov[5][3][t_].update(st_)if(not ie or len(ehs)==ov[4])and len(tfs)==ov[3]else ep.setdefault(t_,{}).setdefault(id(ov),set()).update(st_))for ov in eha for st_ in((pr_.get(id(ov),_ov_t(ov))if pr_ is not None else _ov_t(ov)),)]
  def _m_exit(b,d_i,h_i,c_i):
   nonlocal dyn,hc_;dm,had,org=b[d_i],b[h_i],b[12];[((dm.setdefault(k,set(org.get(k)or())if had else set())),((((dyn:=True),(hc_:=True))if len(u_:=dm[k]|cv_)>4 else _put(dm,k,u_))if(cv_:=vv.get(k))else None))for k in ml[b[c_i]:]];b[c_i],b[h_i]=len(ml),True
  def _sr(nodes,*,reg=True):
   nonlocal dyn
   for x in nodes:
    if reg and(fi:=aid.get(id(x)))is not None:_ra(fi)
    if _isa(x,_At)and _isa(x.value,_N)and(vs:=vv.get(_mi(x.value.id))):
     if x.attr=="__dict__":dyn=True;return
     sn.add(id(x.value));(av[_mi(x.attr)].update(vs)if _isa(x.ctx,_Ld)else None)
    elif _isa(x,ast.AugAssign)and _isa(x.target,_At)and _isa(x.target.value,_N)and(vs:=vv.get(_mi(x.target.value.id))):av[_mi(x.target.attr)].update(vs)
   if not dyn and any(_isa(x,_N)and _mi(x.id)in vv and _isa(x.ctx,_Ld)and id(x)not in sn for x in nodes):dyn=True
  _sv=lambda k,val,undo,mu=None:None if(val is None and k not in vv)else((mu[k].update(val)if(val is not None and mu is not None)else None),(old:=vv.get(k)),(undo.append((k,old))if undo is not None else None),(vv.pop(k,None)if val is None else _put(vv,k,val)),ml.append(k),[b[12].setdefault(k,old)for b in bsk])
  def _wm(stmts,undo=None,mu=None):
   nonlocal dyn,nv,hc_;_undo,_ad=(lambda bu_:[((vv.pop(k,None)if old is None else _put(vv,k,old)),ml.append(k))for k,old in reversed(bu_)]),(lambda df_,ac,au:[(_put(ac,k,ac[k]+1),(au[k].update(v_)if v_ else None))for k,v_ in df_.items()])
   def _rb(bs,m2=None):bu=[];ex=_wm(bs,bu,m2 if m2 is not None else mu);df={k:vv.get(k)for k,_ in bu};_undo(bu);return df,ex
   def _ja(au,ac,nl,emu=None):
    nonlocal dyn,hc_;[(((dyn:=True),(hc_:=True))if len(u:=set(au.get(k,()))|(vv[k]if ac.get(k,0)<nl and k in vv else set())|(emu[k]if(emu and k in emu)else set()))>4 else _sv(k,u if u else None,undo,mu))for k in((set(ac)|set(emu))if emu else set(ac))]
   for st in stmts:
    if dyn:break
    if(pa:=pa_m.get(id(st)))is not None:_sr([st.value,*_ws(st.value)]);(_sr([st.annotation,*_ws(st.annotation)])if _isa(st,_AA)else None);vn,po_v=pa;[pf.add(fi)for fi in ua_.pop(po_v,())if fi in rf];[pf.update(fs_)for ov in eha if(pm_:=ov[0].get(po_v))is not None for t_ in _ov_t(ov)if(fs_:=pm_.pop(t_,None))];sv_=sv_m[id(st)]if id(st)in sv_m else sv_m.setdefault(id(st),nv:=nv+1);[_sv(nm,None,undo,mu)for t in(st.targets if _isa(st,_As)else[st.target])for nm in _tn(t)if nm!=vn];_sv(vn,{sv_},undo,mu);vp[sv_].add(po_v);aav.add(vn)
    elif _isa(st,(_As,_AA))and _isa(st.value,_N)and(vs:=vv.get(_mi(st.value.id)))and(ts:=st.targets if _isa(st,_As)else[st.target])and all(_isa(t,_N)for t in ts):(_sr([st.annotation,*_ws(st.annotation)])if _isa(st,_AA)else None);sn.add(id(st.value));[(_sv(nt_,set(vs),undo,mu),aav.add(nt_))for t in ts for nt_ in(_mi(t.id),)]
    elif _isa(st,(_As,_AA,ast.Delete)):(_ga(st,"value",None)is not None and _sr([st.value,*_ws(st.value)]));(_isa(st,_AA)and _sr([st.annotation,*_ws(st.annotation)]));[((_sr([t,*_ws(t)])if not _isa(t,_N)else None),([_sv(nm,None,undo,mu)for nm in _tn(t)]if not(_isa(st,_AA)and st.value is None)else None))for t in(st.targets if not _isa(st,_AA)else[st.target])]
    elif _isa(st,ast.Return):_sr([st,*_ws(st)]);(tfs and(_dr(tfs[-1],2,tfs[-1][5]),_put(tfs[-1],6,True),_put(tfs[-1],15,tfs[-1][15]+1),[ov[5][2].update(_ov_t(ov))for ov in eha if len(tfs)==ov[3]]));return 1
    elif _isa(st,ast.Raise):_sr([st,*_ws(st)]);b_ov=eha[-1]if(st.exc is None and eha)else None;rtags=(b_ov[1]or(None,))if b_ov is not None else(_exc_cls(st.exc,ex_sh),);_px([(t_,(),{id(ov):(({t_}if t_ in ov[1]else set())if ov is b_ov else(b_ov[6][t_][id(ov)]if(b_ov is not None and t_ in b_ov[6]and id(ov)in b_ov[6][t_])else set(_ov_t(ov))))for ov in eha})for t_ in rtags],ur=True);return 2
    elif _isa(st,ast.Break):(bsk and(_dr(b:=bsk[-1],0,b[1]),_m_exit(b,8,2,10),_put(b,13,b[13]+1),[ov[5][0].update(_ov_t(ov))for ov in eha if len(bsk)==ov[2]]));return 3
    elif _isa(st,ast.Continue):(bsk and(_dr(b:=bsk[-1],1,b[3]),_m_exit(b,9,4,11),_put(b,14,b[14]+1),[ov[5][1].update(_ov_t(ov))for ov in eha if len(bsk)==ov[2]]));return 4
    elif _isa(st,ast.If):
     au,ac,nl,cur,badd,hel,ek=_dd(set),_dd(int),0,st,[],False,1
     while True:
      _sr([cur.test,*_ws(cur.test)]);tv=_const_bool(cur.test)
      if tv is not False:
       bl= [];rs.append(bl);df,ex=_rb(cur.body);rs.pop();[rf.discard(fi)for fi in bl]
       if not ex:nl+=1;badd.extend(bl);ek=0;_ad(df,ac,au)
       else:ek=max(ek,ex)if ek else 0
       if tv is True:hel=True;break
      if len(cur.orelse) ==1 and _isa(cur.orelse[0],ast.If):cur=cur.orelse[0]
      else:
       hel,bl2=bool(cur.orelse),[];rs.append(bl2);df2,ex2=_rb(cur.orelse)if cur.orelse else({},0);rs.pop();[rf.discard(fi)for fi in bl2]
       if not ex2:nl+=1;badd.extend(bl2);ek=0;_ad(df2,ac,au)
       else:ek=max(ek,ex2)if ek else 0
       break
     if hel and ek:return ek
     [_ra(fi)for fi in badd];(_ja(au,ac,nl)if nl else None)
    elif _isa(st,(ast.With,ast.AsyncWith)):
     w_mu,bu_w,bl_w=_dd(set),[],[];rs.append(bl_w);[(_sr([it_.context_expr,*_ws(it_.context_expr)]),((_sr([it_.optional_vars,*_ws(it_.optional_vars)])if not _isa(it_.optional_vars,_N)else None),[_sv(nm,None,bu_w,w_mu)for nm in _tn(it_.optional_vars)])if it_.optional_vars is not None else None)for it_ in st.items];ex_w=_wm(st.body,bu_w,w_mu);rs.pop();([rf.discard(fi)for fi in bl_w]if ex_w else(rs[-1].extend(bl_w)if rs else None));df_w={k:vv.get(k)for k,_ in bu_w};_undo(bu_w)
     if ex_w in(1,3,4)and _w_pure(st):return ex_w
     acc_w,cnt_w=_dd(set),_dd(int);_ad(df_w,cnt_w,acc_w);_ja(acc_w,cnt_w,2,w_mu)
    elif _isa(st,_TRY_ST):
     tm0=len(ml);sb_=[len(rs),set(),False,set(),False,set(),False,[{},{},{}],{},{},tm0,tm0,{},0,0,0,{},{},[],{}]if st.finalbody else None;((bsk.append(sb_),tfs.append(sb_))if sb_ is not None else None);eh_=[len(rs),{},{},len(tfs),[],{}]if st.handlers else None;(ehs.append(eh_)if eh_ is not None else None);t_mu,el_mu,au,ac,nl,adt,ek,bl_b,bu_b=_dd(set),_dd(set),_dd(set),_dd(int),0,set(),1,[],[];rs.append(bl_b);ex_b=_wm(st.body,bu_b,t_mu);(ehs.pop()if eh_ is not None else None);(ex_b:=_wm(st.orelse,bu_b,el_mu))if(not ex_b and st.orelse)else None;df_b={k:vv.get(k)for k,_ in bu_b};_undo(bu_b);rs.pop();[rf.discard(fi)for fi in bl_b];((nl:=nl+1),adt.update(bl_b),(ek:=0),_ad(df_b,ac,au))if not ex_b else(ek:=max(ek,ex_b))
     if st.handlers:
      prs,h_u,h_c,n_hl,h_mu={k:vv.get(k)for k in t_mu},_dd(set),_dd(int),0,_dd(set);[(((dyn:=True),(hc_:=True))if len(u_t:=vv.get(k,set())|v_)>4 else(_put(vv,k,u_t),ml.append(k)))for k,v_ in t_mu.items()];bpo={};[[bpo.setdefault(a_,{}).setdefault(t_,set()).add(fi)for a_ in _ancs(fd[fi][3])]for t_,fs_ in eh_[1].items()for fi in fs_ if fi not in pf and fd[fi][3]];lvt,flt,ist,cht=set(eh_[1]),set(),bool(_ga(ast,"TryStar",())and _isa(st,ast.TryStar)),set();ptb=not ist and _pure_try_body(st.body,ex_sh)and None not in eh_[1];ov=[bpo,frozenset(),len(bsk),len(tfs),len(ehs),[set(),set(),set(),_dd(set)],eh_[5]];eha.append(ov)
      for h in st.handlers:
       if dyn:break
       ht=_h_types(h,ex_sh,ist);mt_=frozenset(t_ for t_ in lvt if _exc_match(t_,ht));cht_t=tuple(cht)if cht else()
       if ht==()or(not ist and ht is not None and cht_t and all(_iss(c_,cht_t)for c_ in ht))or(ptb and not mt_):continue
       ov[1]=frozenset();(h.type is not None and _sr([h.type,*_ws(h.type)]));ov[1]=mt_;bl_h,bu_h=[],[];rs.append(bl_h);(_sv(_mi(h.name),None,bu_h,h_mu)if h.name else None);ex_h=_wm(h.body,bu_h,h_mu);df_h={k:vv.get(k)for k,_ in bu_h};_undo(bu_h);rs.pop();[rf.discard(fi)for fi in bl_h];lvt={t_ for t_ in lvt if not _exc_consume(t_,ht)};(cht.update(ht)if(not ist and ht is not None)else None);((n_hl:=n_hl+1),adt.update(bl_h),flt.update(mt_),(ek:=0),_ad(df_h,h_c,h_u))if not ex_h else(ek:=max(ek,ex_h)if ek else 0)
      eha.pop();[adt.update(eh_[1].get(t_,()))for t_ in flt];(bsk and([bsk[-1][1].update(eh_[1].get(t_,()))for t_ in ov[5][0]],[bsk[-1][3].update(eh_[1].get(t_,()))for t_ in ov[5][1]]));(tfs and[tfs[-1][5].update(eh_[1].get(t_,()))for t_ in ov[5][2]]);(ov[5][3]and(te_:=ehs[-1][1]if(ehs and len(tfs)==ehs[-1][3])else(tfs[-1][16]if tfs else None))is not None and[te_.setdefault(rt_,set()).update(eh_[1].get(t_,()))for rt_,ss_ in ov[5][3].items()for t_ in ss_]);(lvt and _px([(t_,eh_[1][t_],eh_[5].get(t_))for t_ in lvt],ur=(sb_ is None)));h_ent={k:vv.get(k)for k in(set(t_mu)|set(h_c))};_undo(list(prs.items()));(n_hl and((nl:=nl+n_hl),[(_put(ac,k,ac[k]+n_hl),(au[k].update(h_u[k])if k in h_u else None),(au[k].update(h_ent[k])if(h_c[k]<n_hl and h_ent[k])else None))for k in h_ent]));[t_mu[k].update(v_)for k,v_ in h_mu.items()]
     ((bsk.pop(),tfs.pop())if sb_ is not None else None);[t_mu[k].update(v_)for k,v_ in el_mu.items()];(mu is not None and[mu[k].update(v_)for k,v_ in t_mu.items()]);ks_f=(set(ac)|set(t_mu)|set(sb_[8])|set(sb_[9]))if st.finalbody else set();prf={k:vv.get(k)for k in ks_f};(nl and _ja(au,ac,nl));ex_f=0
     if not st.finalbody:[_ra(fi)for fi in adt]
     else:
      et_=(ehs[-1][1],ehs[-1][4])if(ehs and len(tfs)==ehs[-1][3])else((tfs[-1][16],tfs[-1][18])if tfs else(None,None));f_mu,pf_bc,pf_cc,pf_c0,pf_c1,pf_rc,pf_ec=_dd(set),(bsk[-1][13]if bsk else 0),(bsk[-1][14]if bsk else 0),(bsk[-1][10]if bsk else 0),(bsk[-1][11]if bsk else 0),(tfs[-1][15]if tfs else 0),(len(et_[1])if et_[1]is not None else 0);all_s=adt|sb_[1]|sb_[3]|sb_[5]|(set().union(*sb_[16].values())if sb_[16]else set());f_ent=[fi for fi in all_s if fi not in rf];[_ra(fi,False)for fi in f_ent]
      ft_m,bk_m,ct_m=({k:vv.get(k,set())for k in ks_f}if nl else None),({k:(sb_[8][k]if k in sb_[8]else(prf.get(k)or set()))for k in ks_f}if sb_[2]else None),({k:(sb_[9][k]if k in sb_[9]else(prf.get(k)or set()))for k in ks_f}if sb_[4]else None);ex_m={k:(prf.get(k)or set())|t_mu.get(k,set())|(ft_m[k]if ft_m else set())|(bk_m[k]if bk_m else set())|(ct_m[k]if ct_m else set())for k in ks_f};((dyn:=True),(hc_:=True))if any(len(v_)>4 for v_ in ex_m.values())else None;f_res,ex_k={},tuple((k,frozenset(v_))for k,v_ in sorted(ex_m.items())if v_)
      def _eval_f(vm,is_ex=False):
       nonlocal hc_
       if(fk_:=tuple((k,frozenset(v_))for k,v_ in sorted(vm.items())if v_))in f_res:return f_res[fk_]
       if not is_ex:
        if fn_b[0]<=0:hc_=True;return f_res[ex_k]
        fn_b[0]-=1
       fs_,bu_,bl_=[],[],[];[_sv(k,v_ or None,fs_)for k,v_ in vm.items()if(v_ or None)!=vv.get(k)];rs.append(bl_);er=_wm(st.finalbody,bu_,f_mu);dr={k:vv.get(k)for k,_ in bu_};_undo(bu_);_undo(fs_);rs.pop();[rf.discard(fi)for fi in bl_];f_res[fk_]=(er,dr,bl_);return f_res[fk_]
      (ex_f,df_ex,bl_ex),(_,df_ft,bl_ft),(_,df_bk,bl_bk),(_,df_ct,bl_ct)=(_eval_f(ex_m,True)if not dyn else(0,{},[])),(_eval_f(ft_m)if(not dyn and ft_m is not None)else(0,{},[])),(_eval_f(bk_m)if(not dyn and bk_m is not None)else(0,{},[])),(_eval_f(ct_m)if(not dyn and ct_m is not None)else(0,{},[]));[rf.discard(fi)for fi in f_ent];(mu is not None and[mu[k].update(v_)for k,v_ in f_mu.items()]);f_brk,f_cnt,f_ret=(bool(bsk)and bsk[-1][13]>pf_bc),(bool(bsk)and bsk[-1][14]>pf_cc),(bool(tfs)and tfs[-1][15]>pf_rc)
      if bsk:
       ob_=bsk[-1];(ob_[1].update(all_s)if f_brk else None);(ob_[3].update(all_s)if f_cnt else None)
       if ex_f==0:
        def _prop(ai_,hi_,di_,ci_,ki_,df_,bl_,c_pre):
         nonlocal dyn,hc_;_dr(ob_,ki_,ob_[ai_]);ob_[ai_].update(sb_[ai_]);ob_[ai_].update(bl_);te_c=max(tm0,ob_[ci_]);[((vo_:=(df_[k_]or set())if k_ in df_ else(sb_[di_][k_]if k_ in sb_[di_]else((prf[k_]if k_ in prf else vv.get(k_))or set()))),ob_[di_].setdefault(k_,set(ob_[12].get(k_)or())if ob_[hi_]else set()),(((dyn:=True),(hc_:=True))if len(u_:=ob_[di_][k_]|vo_)>4 else _put(ob_[di_],k_,u_)))for k_ in(set(ml[c_pre:te_c])|set(sb_[di_])|set(df_))];ob_[hi_],ob_[ci_]=True,te_c;[ov[5][0 if ai_==1 else 1].update(_ov_t(ov))for ov in eha if len(bsk)==ov[2]]
        (_prop(1,2,8,10,0,df_bk,bl_bk,pf_c0),_put(ob_,13,ob_[13]+1))if sb_[2]else None;(_prop(3,4,9,11,1,df_ct,bl_ct,pf_c1),_put(ob_,14,ob_[14]+1))if sb_[4]else None
      if tfs:otf=tfs[-1];(otf[5].update(all_s)if f_ret else None);((_dr(otf,2,otf[5]),otf[5].update(sb_[5]),otf[5].update(bl_ex),_put(otf,6,True),_put(otf,15,otf[15]+1),[ov[5][2].update(_ov_t(ov))for ov in eha if len(tfs)==ov[3]])if(ex_f==0 and sb_[6])else None)
      (et_[0]is not None and len(et_[1])>pf_ec and[et_[0][t_].update(all_s)for t_ in set(et_[1][pf_ec:])]);(ex_f==0 and sb_[16]and _px([(t_,fs_,sb_[19].get(t_))for t_,fs_ in sb_[16].items()],xa=bl_ex,ur=True));(ex_f==0 and nl and([_ra(fi)for fi in(adt|set(bl_ft))],[_sv(k,v_,undo,mu)for k,v_ in df_ft.items()]))
     if ex_f or ek:return ex_f or ek
    elif _MATCH_ST and _isa(st,_MATCH_ST):
     _sr([st.subject,*_ws(st.subject)]);au,ac,nl,adm,hir,ek=_dd(set),_dd(int),0,[],False,1
     for cs in st.cases:
      bl_c,bu_c= [],[];rs.append(bl_c);p_nds= [cs.pattern,*_ws(cs.pattern)];_sr(p_nds,reg=False);[_sv(_mi(nm),None,bu_c,mu)for n_ in p_nds if _isa(n_,_BIND_N)and _isa((nm:=_bind_nm(n_)),str)];(cs.guard is not None and _sr([cs.guard,*_ws(cs.guard)]))
      ex_c=_wm(cs.body,bu_c,mu);df_c= {k:vv.get(k)for k,_ in bu_c};_undo(bu_c);rs.pop();[rf.discard(fi)for fi in bl_c]
      if not ex_c:nl+=1;adm.extend(bl_c);ek=0;_ad(df_c,ac,au)
      else:ek=max(ek,ex_c)if ek else 0
      if _is_irref(cs):hir=True;break
     if hir and ek:return ek
     [_ra(fi)for fi in adm];(_ja(au,ac,nl if hir else(nl+1))if nl else None)
    elif _isa(st,_LOOP_ST):
     if(wtv:=(_const_bool(st.test)if _isa(st,_Wh)else(False if(_isa(st,ast.For)and _is_empty_iter(st.iter))else None)))is False:
      (_sr([st.test,*_ws(st.test)])if _isa(st,_Wh)else None)
      if st.orelse and(ex_o:=_wm(st.orelse,undo,mu)):return ex_o
      continue
     (not _isa(st,_Wh)and _sr([st.iter,*_ws(st.iter)]));iov,brf,it_n={},set(),0
     while not dyn:
      bu_in,bu_bd,bl_bk,bl_lp=[],[],[],[];[_sv(k_,u_,bu_in)for k_,u_ in iov.items()];m0=len(ml);rs.append(bl_bk);[_ra(fi)for fi in brf];rs.append(bl_lp)
      bkl=[len(rs)-2,set(),False,set(),False,None,0,[{},{},{}],{},{},m0,m0,{},0,0,0];bsk.append(bkl)
      (_sr([st.test,*_ws(st.test)])if _isa(st,_Wh)else((_sr([st.target,*_ws(st.target)])if not _isa(st.target,_N)else None),[_sv(nm,None,bu_bd)for nm in _tn(st.target)]))
      ex_lp=_wm(st.body,bu_bd,mu);bsk.pop();end_k= {k_:vv.get(k_)for k_ in bkl[12]}if ex_lp==0 else{};rs.pop();rs.pop();_undo(bu_bd);_undo(bu_in);[rf.discard(fi)for fi in bl_lp];[rf.discard(fi)for fi in bl_bk]
      chg=False
      for k_ in(set(end_k) |set(bkl[9])):
       base_=bkl[12][k_]if k_ in bkl[12]else(iov[k_]if k_ in iov else vv.get(k_))
       if len(u_:= (base_ or set()) | (end_k.get(k_)or set()) | (bkl[9].get(k_,set())if bkl[4]else set())) >4:dyn=hc_=True;break
       if u_!= (base_ or set()):iov[k_] =u_;chg=True
      nb_rf= (set(bl_lp)if ex_lp==0 else set()) |bkl[3]
      if dyn or(not chg and nb_rf<=brf):break
      if it_n>=16 or lp_b[0] <=0:dyn=hc_=True;break
      brf,it_n=brf|nb_rf,it_n+1;lp_b[0] -=1
     if dyn:break
     if wtv is True and not bkl[2]:return ex_lp if ex_lp in(1,2)else 2
     def _mu_k(ks,f_):
      nonlocal dyn,hc_;[(((dyn:=True),(hc_:=True))if len(u_:=f_(k_,iov[k_]if k_ in iov else vv.get(k_))) >4 else _sv(k_,u_ or None,undo,mu))for k_ in ks]
     if wtv is True:[_ra(fi)for fi in bkl[1]];[_sv(k_,(bkl[8][k_]if k_ in bkl[8]else iov[k_])or None,undo,mu)for k_ in(set(iov) |set(bkl[8]))]
     elif st.orelse and not bkl[2]:
      [_ra(fi)for fi in brf];[_sv(k_,u_,undo,mu)for k_,u_ in iov.items()]
      if ex_o:=_wm(st.orelse,undo,mu):return ex_o
     elif st.orelse:
      bu_o,bl_o= [],[];rs.append(bl_o);[_ra(fi)for fi in brf if fi not in rf];[_sv(k_,u_,bu_o)for k_,u_ in iov.items()];ex_o=_wm(st.orelse,bu_o,mu);df_o= {k_:vv.get(k_)for k_,_ in bu_o};rs.pop();_undo(bu_o);[rf.discard(fi)for fi in bl_o]
      if ex_o!=0:[_ra(fi)for fi in bkl[1]];[_sv(k_,(bkl[8][k_]if k_ in bkl[8]else iov[k_])or None,undo,mu)for k_ in(set(iov) |set(bkl[8]))]
      else:[_ra(fi)for fi in(bkl[1] |brf|set(bl_o))];_mu_k(set(iov) |set(bkl[8]) |set(df_o),lambda k_,c_:(bkl[8][k_]if k_ in bkl[8]else(c_ or set())) | ((df_o[k_]or set())if k_ in df_o else(c_ or set())))
     else:[_ra(fi)for fi in(bkl[1] |brf)];_mu_k(set(iov) |set(bkl[8]),lambda k_,c_:(c_ or set()) | (bkl[8].get(k_,set())if bkl[2]else set()))
    elif not _isa(st,_SCOPES):_sr([st,*_ws(st)])
   return 0
  _wm(fn.body);(hc_ and notes is not None and notes.append(f"{rel}: unused-argparse static analysis hit precision budget in `{_disp_id(fn.name)}()` (skipped/degraded conservatively)"))
  fbm,fbf=(mod_bm,set(),set(fsh),um_c),(mod_bf,set(),set(fsh),uf_c);dbi,add_m,add_f=_collect_bi(rnd,fbm,fbf,chk_dyn=True,mi=_mi);dyn=dyn or dbi;gl_nl,(fs0,fpriv,dsub)={_mi(nm)for n in snds if _isa(n,(ast.Global,ast.Nonlocal))for nm in n.names},_nested_free(rsb,(mod_bm,fbm[1]|add_m,fbm[2]-add_m,um_c),(mod_bf,fbf[1]|add_f,fbf[2]-add_f,uf_c),cls_info=ci_);fsub={_mi(nm)for nm in fs0}
  all_p=pp_|set(cp_)|set(cp_.values())|set(sp.values())|{po for*_,po in fd if po};own,lp_={**{p:p for p in all_p},**{g:_groot_n(g)for g in gp},**{s:_groot_n(par)for s,par in sp.items()}},(ctp|set(gp)|set(sp)|set(cp_));(fpriv and _mpt and fsub.update(_mpt(fpriv,cls_n,aav|set(own))))
  if dyn or dsub or(aav&(gl_nl|fsub)):continue
  sc_=tr_c|tr_b|{id(n.value)for n in rnd if _isa(n,ast.Expr)and _isa(n.value,_Ca)};pcid={id(n.func.value)for n in rnd if _isa(n,_Ca)and id(n)in sc_ and _isa(n.func,_At)and _isa(n.func.value,_N)and(vn:=_mi(n.func.value.id))in own and((vn in all_p)or(vn in sp and n.func.attr=="add_parser")or(vn in gp and(n.func.attr=="add_argument" or n.func.attr in _GM)))}
  dp_|={_mi(n.id)for n in rnd if _isa(n,_N)and _isa(n.ctx,_St)and id(n)not in sst}|{_mi(nm)for nm in _fn_param_names(fn.args)}|gl_nl|fsub|{_mi(nm)for n in rnd if _isa(n,_BIND_N)and _isa((nm:=_bind_nm(n)),str)}|{_mi(a.asname or a.name.split(".")[0])for n in rnd if _isa(n,(_Im,_IF))for a in n.names if a.name!="*"}|{_mi(n.name)for n in rsb if _isa(n,(_Fn,_AFn,_Cl))}
  ep_,dfn,upa={own[kn]for n in rnd if _isa(n,_N)and(kn:=_mi(n.id))in own and _isa(n.ctx,_Ld)and id(n)not in pcid}|{own[k]for k in own if k not in lp_ or k in dp_},_disp_id(fn.name),{(p,d)for d,vs in av.items()for v in vs for p in vp[v]}
  [conf.append(_f("UNUSED-ARGPARSE-FLAG",rel,ln,f"CLI flag destination `{'<REDACTED_SECRET>' if is_sec_d else _cap_id(dest)}` is parsed by argparse in `{dfn}()` but never read"))for fi,(dest,is_sec_d,ln,po)in enumerate(fd)if fi in pf and po and(anc:=_ancs(po))and any(a in pp_ for a in anc)and not any(a in ep_ for a in anc)and not any((a,_md(dest))in upa for a in anc)]
 return conf
