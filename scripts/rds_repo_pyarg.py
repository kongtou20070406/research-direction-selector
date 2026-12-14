"""Python AST argparse unused-flag control-flow analyzer (stdlib only; companion to rds_repo_pyast)."""
from __future__ import annotations
import ast as _a,bisect,builtins as _bi,errno as _en,hashlib,re,sys;from collections import defaultdict as _dd;from pathlib import Path;sys.dont_write_bytecode=True;((_HERE:=str(Path(__file__).resolve().parent))not in sys.path and sys.path.insert(0,_HERE))
import rds_repo_scrub as _sc;_fs,_BE,_OE,_ga,_i,_s=frozenset,BaseException,OSError,getattr,isinstance,issubclass;_fs0=_fs();_LEG_RE,_KM,_GM=re.compile(r"\b(legacy|compat|compatibility|deprecated|no-?op|ignored|unused)\b",re.I),_fs({"parse_known_args","parse_known_intermixed_args"}),_fs({"add_argument_group","add_mutually_exclusive_group"});_PM,_N,_At,_As,_AA,_Ca,_Co,_Ld,_St,_Fn,_AFn,_Cl,_Tu=_KM|{"parse_args","parse_intermixed_args"},_a.Name,_a.Attribute,_a.Assign,_a.AnnAssign,_a.Call,_a.Constant,_a.Load,_a.Store,_a.FunctionDef,_a.AsyncFunctionDef,_a.ClassDef,_a.Tuple
_TA=_ga(_a,"TypeAlias",());_COMPS,_SCOPES,_BIND_N,_TS=(_a.ListComp,_a.SetComp,_a.DictComp,_a.GeneratorExp),(_Fn,_AFn,_Cl,_a.Lambda,_a.ListComp,_a.SetComp,_a.DictComp,_a.GeneratorExp,_TA),(_a.ExceptHandler,_ga(_a,"MatchAs",()),_ga(_a,"MatchStar",()),_ga(_a,"MatchMapping",())),_ga(_a,"TryStar",());_LOOP_ST,_TRY_ST,_MATCH_ST,_MC_T,_MA,_MO=(_a.For,_a.AsyncFor,_a.While),(_a.Try,_TS),_ga(_a,"Match",()),_ga(_a,"match_case",()),_ga(_a,"MatchAs",()),_ga(_a,"MatchOr",())
_ic,_put,_Wh,_Sr,_Im,_IF,_hrs=_a.iter_child_nodes,(lambda d,k,v:d.__setitem__(k,v)),_a.While,_a.Starred,_a.Import,_a.ImportFrom,_sc.has_secret_raw;_p=_put
_BI_EXC,_EG_T,_DYN_AT={k:v for k,v in vars(_bi).items()if _i(v,type)and _s(v,_BE)},tuple(v for k in("BaseExceptionGroup","ExceptionGroup")if _i((v:=_ga(_bi,k,None)),type)and _s(v,_BE)),_fs(("__dict__","__getattribute__","__getattr__","__getstate__","__reduce__","__reduce_ex__","__repr__","__str__","__eq__","__ne__","__contains__","_get_kwargs","_get_args"));_Z_EXC=_fs(c for c in _BI_EXC.values()if not(_EG_T and _s(c,_EG_T))and not(_s(c,UnicodeError)and c is not UnicodeError))
_cap_id,_f,_disp_id,_bind_nm,_fn_param_names=(lambda s:s if len(s)<=80 else f"{s[:48]}...#{hashlib.sha256(s.encode('utf-8','replace')).hexdigest()[:8]}"),(lambda cd,p,ln,msg:{"code":cd,"path":p,"line":ln,"message":msg}),(lambda s:"<REDACTED_SECRET>" if _hrs(s,is_test=False)else _cap_id(s)),(lambda n:_ga(n,"name",None)or _ga(n,"rest",None)),(lambda a:{x.arg for x in(*a.posonlyargs,*a.args,*a.kwonlyargs)}|({a.vararg.arg}if a.vararg else set())|({a.kwarg.arg}if a.kwarg else set()))
def _ead(c,tx="",slns=None,lidx=None,ssrt=None,pfx=_fs("-")):
 if any(kw.arg is None for kw in c.keywords)or any(not(_i(a,_Co)and _i(a.value,str))for a in c.args):return None
 kws={kw.arg:kw.value for kw in c.keywords if kw.arg};act,hk=kws.get("action"),kws.get("help")
 if(_i(act,_Co)and _i(act.value,str)and act.value in("help","version"))or(_i(hk,_Co)and _i(hk.value,str)and _LEG_RE.search(hk.value)):return None
 ropt,el=[a.value for a in c.args if _i(a,_Co)and _i(a.value,str)],(_ga(c,"end_lineno",None)or c.lineno);lo,hi=_sc.phys_to_sp_bounds(tx,c.lineno,el,idx=lidx)if(slns and tx)else(c.lineno,el);isl=bool(slns)and((bisect.bisect_left(ssrt,lo)<bisect.bisect_right(ssrt,hi))if ssrt is not None else any(lo<=ln<=hi for ln in slns));return(((d:=dk.value),(isl or any(_hrs(x,is_test=False)for x in(*ropt,d))))if(_i(dk:=kws["dest"],_Co)and _i(dk.value,str)and dk.value)else None)if "dest" in kws else(None if not(onm:=[o for o in ropt if o and o[0]in pfx])else((o0:=next((o for o in onm if len(o)>1 and o[1]in pfx),onm[0])),(d:=o0[next((k for k,ch in enumerate(o0)if ch not in pfx),len(o0)):].replace("-","_")),(isl or any(_hrs(x,is_test=False)for x in(*onm,d))))[1:])
_is_empty_iter,_is_ne_iter,_w_pure,_np,_px0=(lambda e:(_i(e,(_Tu,_a.List,_a.Set))and not e.elts)or(_i(e,_a.Dict)and not e.keys)or(_i(e,_Co)and _i(e.value,(str,bytes))and not e.value)),(lambda e:(_i(e,(_Tu,_a.List,_a.Set))and any(not _i(x,_Sr)for x in e.elts))or(_i(e,_a.Dict)and any(k is not None for k in e.keys))or(_i(e,_Co)and _i(e.value,(str,bytes))and bool(e.value))),(lambda st:len(st.items)==1 and((ov_:=st.items[0].optional_vars)is None or _i(ov_,_N))and _pe(st.body)),(lambda s:_i(s,_a.Pass)or(_i(s,_a.Expr)and _i(s.value,_Co))),(lambda s:_i(s,(_a.Break,_a.Continue))or(_i(s,_a.Return)and(s.value is None or _i(s.value,_Co))))
def _const_bool(e,inv=False):
 while _i(e,_a.UnaryOp)and _i(e.op,_a.Not):inv,e=not inv,e.operand
 return((not bool(e.value))if inv else bool(e.value))if _i(e,_Co)else(inv if _is_empty_iter(e)else None)
_cb,_ccmp=_const_bool,(lambda op,a,b:None if not(_i(a,_Co)and _i(b,_Co))else((a.value==b.value)if _i(op,_a.Eq)else((a.value!=b.value)if _i(op,_a.NotEq)else((a.value is b.value)if _i(op,_a.Is)else((a.value is not b.value)if _i(op,_a.IsNot)else(None if not((_i(a.value,(int,float))and _i(b.value,(int,float)))or(type(a.value)is type(b.value)and _i(a.value,(str,bytes))))else((a.value<b.value)if _i(op,_a.Lt)else((a.value<=b.value)if _i(op,_a.LtE)else((a.value>b.value)if _i(op,_a.Gt)else((a.value>=b.value)if _i(op,_a.GtE)else None))))))))))
def _pe(ss):
 stk=[iter(ss)]
 while stk:
  if(s_:=next(stk[-1],None))is None:stk.pop()
  elif _np(s_):continue
  elif _px0(s_):return True
  elif _i(s_,_a.If)and(tv:=_cb(s_.test))is not None:stk.append(iter(s_.body if tv else s_.orelse))
  else:return False
 return False
def _oc(e,sh):
 if len(e.args)==2 and not e.keywords and type(ev:=e.args[0].value if(_i(e.args[0],_Co)and type(e.args[0].value)is int)else(_ga(_en,e.args[0].attr,None)if(_i(e.args[0],_At)and _i(e.args[0].value,_N)and e.args[0].value.id=="errno" and "@errno" in sh and "errno" not in sh)else None))is int:
  try:return sc if(sc:=type(_OE(ev,"")))is not _OE else(_OE,_fs0)
  except _BE:return None
 return(_OE,_fs0)
def _ec(e,sh):return None if("*" in sh or e is None)else((c if(e.id not in sh and(c:=_BI_EXC.get(e.id))in _Z_EXC)else None)if _i(e,_N)else(None if(not(_i(e,_Ca)and _i(e.func,_N))or e.func.id in sh or(c:=_BI_EXC.get(e.func.id))not in _Z_EXC)else(c if(not e.args and not e.keywords)else(None if(e.keywords or any(_i(a,_Sr)for a in e.args))else(_oc(e,sh)if(c is _OE and len(e.args)==2)else(None if((_s(c,_OE)and len(e.args)>=3)or(_s(c,SyntaxError)and len(e.args)>=2))else c))))))
def _ptb(ss,sh,br=False):
 stk=[[iter(ss),0,0]]
 def _uw():
  while stk and stk.pop()[1]!=2:pass
  (stk and _p(stk[-1],2,1))
 while stk:
  if(s_:=next(stk[-1][0],None))is None:((f:=stk.pop())[1]==3 and f[2]and _uw())
  elif _np(s_):continue
  elif _px0(s_)or(_i(s_,_a.Raise)and s_.cause is None and((br and s_.exc is None)or(s_.exc is not None and(_i(s_.exc,_N)or(_i(s_.exc,_Ca)and not s_.exc.keywords and all(_i(a,_Co)for a in s_.exc.args)))and _i(_ec(s_.exc,sh),type)))):_uw()
  elif _i(s_,_a.If)and(tv:=_cb(s_.test))is not None:stk.append([iter(s_.body if tv else s_.orelse),1,0])
  elif _i(s_,_a.Try)and not s_.handlers and not s_.orelse:stk.extend(([iter(s_.finalbody),3,0],[iter(s_.body),2,0]))
  else:return False
 return True
_ht=lambda h,sh:None if("*" in sh and h.type is not None)else((_BE,)if h.type is None else(()if not(ns:=h.type.elts if _i(h.type,_Tu)else(h.type,))else(tuple(dict.fromkeys(out))if len(out:=[c for x in ns if _i(x,_N)and x.id not in sh and(c:=_BI_EXC.get(x.id))is not None and not(_EG_T and _s(c,_EG_T))])==len(ns)else None)))
_em,_er,_nr=(lambda t,ht:False if ht==()else(True if(t is None or ht is None)else((any(_s(r,ht)for r in t[0])or any(not(t[1]and _s(x,tuple(t[1])))for x in ht))if(_i(t,tuple)and len(t)==3)else((_s(t[0],ht)or any(_s(x,t[0])and not(t[1]and _s(x,tuple(t[1])))for x in ht))if _i(t,tuple)else _s(t,ht))))),(lambda t,ht:(t,)if(ht is None or ht==())else((()if _BE in ht else((_fs((_BE,)),_fs(ht),1),))if t is None else((()if any(_s(r,ht)for r in t[0])else((t[0],t[1]|_fs(ht),1),))if(_i(t,tuple)and len(t)==3)else((()if _s(t[0],ht)else(((t[0],t[1]|ss),)if(ss:=_fs(x for x in ht if _s(x,t[0])))else(t,)))if _i(t,tuple)else(()if _s(t,ht)else(t,)))))),(lambda t,ht:(t,)if(ht is None or ht==())else(tuple((_fs((_BE,x)),_fs0,1)for x in ht)if t is None else(((t,)if any(_s(r,ht)for r in t[0])else tuple((t[0]|{x},t[1],1)for x in ht if not(t[1]and _s(x,tuple(t[1])))))if(_i(t,tuple)and len(t)==3)else(((t,)if _s(t[0],ht)else tuple((x,_fs(e for e in t[1]if _s(e,x)))for x in ht if _s(x,t[0])and not(t[1]and _s(x,tuple(t[1])))))if _i(t,tuple)else((t,)if _s(t,ht)else())))))
def _is_irref_p(pat):
 q_=[pat]
 while q_:
  if _MA and _i(u_:=q_.pop(),_MA):
   if u_.pattern is None:return True
   q_.append(u_.pattern)
  elif _MO and _i(u_,_MO):q_.extend(u_.patterns)
 return False
_is_irref=lambda cs:cs.guard is None and _is_irref_p(cs.pattern)
def scan_unused_argparse(rel,tx,fns,mod_bm,mod_bf,esec,lidx,ssrt,_sp_pos,hp,notes=None):
 _ws,_tgt_names,_collect_bi,_nested_free=hp[:4];fn_cls,conf,_mpt,_reach_ids,xs,_rfb,rfb_c,_gt,m_bud,fut_ann=(hp[4]if len(hp)>4 else{}),[],(hp[5]if len(hp)>5 else None),hp[6],(hp[7]if len(hp)>7 else _fs0),(hp[8]if len(hp)>8 else None),{},(_a.stmt,_a.ExceptHandler,*(_MC_T if _i(_MC_T,tuple)else(_MC_T,))),*(mod_bf if(_i(mod_bf,tuple)and len(mod_bf)==2)else(False,False))
 for fn in fns:
  fm_=fn_cls.get(id(fn));ci_,fc_,fdm_=(fm_[:3]if(_i(fm_,tuple)and len(fm_)>=3 and(fm_[0]is None or _i(fm_[0],tuple)))else(fm_,0,None));cls_n,pfx_c,lp_c=ci_[:3]if ci_ else("","",0);_md=(lambda a:("\x00"+a[lp_c:])if(len(a)>lp_c+2 and a.startswith(pfx_c)and a[lp_c:lp_c+2]=="__" and not a.endswith("__"))else a)if ci_ else(lambda a:a);_mi=(lambda a:("\x00"+a)if(a.startswith("__")and not a.endswith("__"))else _md(a))if ci_ else(lambda a:a);_mbc={};_mb=(lambda a:_mbc[a]if a in _mbc else _mbc.setdefault(a,f"{pfx_c}{a}" if(a.startswith("__")and not a.endswith("__"))else a))if ci_ else(lambda a:a);_tn=lambda t:(_mi(nm)for nm in _tgt_names(t));subs=[];snds=list(_ws(fn,subs));is_m=fn.name=="<module>";ev_an=is_m and not fut_ann
  if not any(_i(n,_Ca)and _i(n.func,_At)and n.func.attr in _PM for n in snds):continue
  rids,rsb,rnd,stk=_reach_ids(fn.body),[],[],list(reversed(fn.body))
  while stk:
   if _i(nd:=stk.pop(),_gt)and id(nd)not in rids:continue
   (rsb.append(nd)if _i(nd,_SCOPES)else(rnd.append(nd),stk.extend(reversed(list(nd.values[:next((j+1 for j,v in enumerate(nd.values)if _cb(v)is(False if _i(nd.op,_a.And)else True)),len(nd.values))])if _i(nd,_a.BoolOp)else(([nd.test,nd.body if tv else nd.orelse]if(tv:=_cb(nd.test))is not None else list(_ic(nd)))if _i(nd,_a.IfExp)else(([nd.left,*nd.comparators[:next((j+1 for j,(op,c)in enumerate(zip(nd.ops,nd.comparators))if _ccmp(op,nd.left if j==0 else nd.comparators[j-1],c)is False),len(nd.comparators))]])if _i(nd,_a.Compare)else([c for c in _ic(nd)if c is not nd.annotation]if(_i(nd,_AA)and not ev_an)else list(_ic(nd)))))))))
  fsh,fd,p_cs,tr_c,tr_b,ctp,sst,gp,sp,cp_,pp_,pm,dp_,sp_,bp_,dyn,hc_=({_mi(nm)for nm in _fn_param_names(fn.args)}|{_mi(n.name)for n in subs if _i(n,(_Fn,_AFn,_Cl))}|{_mi(n.name.id)for n in subs if _TA and _i(n,_TA)and _i(n.name,_N)}|{_mi(nm)for n in snds if _i(n,_BIND_N)and _i((nm:=_bind_nm(n)),str)}),[],[],set(),set(),set(),set(),{},{},{},set(),{},set(),set(),False,False,False;_reg_pfx=lambda c,tn:(dp_.add(tn)if(len(c.args)>=7 or any(_i(a,_Sr)for a in c.args)or any(kw.arg is None for kw in c.keywords))else[(pm.setdefault(tn,_fs(kw.value.value))if(_i(kw.value,_Co)and _i(kw.value.value,str)and kw.value.value)else dp_.add(tn))for kw in c.keywords if kw.arg=="prefix_chars"])
  for n in rnd:
   if _i(n,(_As,_AA))and _i(n.value,_Ca)and len(raw_ts:=(n.targets if _i(n,_As)else[n.target]))==1 and _i(tgt:=raw_ts[0],_N):
    fc,tn=n.value.func,_mi(tgt.id)
    if(_i(fc,_N)and fc.id=="ArgumentParser")or(_i(fc,_At)and fc.attr=="ArgumentParser"):(dp_.add(tn)if tn in sp_ else sp_.add(tn));ctp.add(tn);sst.add(id(tgt));_reg_pfx(n.value,tn)
    elif _i(fc,_At)and fc.attr in _GM and _i(fc.value,_N):(dp_.add(tn)if tn in sp_ else sp_.add(tn));gp[tn]=_mi(fc.value.id);tr_b.add(id(n.value));sst.add(id(tgt));_reg_pfx(n.value,tn)
    elif _i(fc,_At)and fc.attr=="add_subparsers" and _i(fc.value,_N):(dp_.add(tn)if tn in sp_ else sp_.add(tn));sp[tn]=_mi(fc.value.id);tr_b.add(id(n.value));sst.add(id(tgt))
    elif _i(fc,_At)and fc.attr=="add_parser" and(par:=_mi(fc.value.id)if _i(fc.value,_N)else(_mi(fc.value.func.value.id)if _i(fc.value,_Ca)and _i(fc.value.func,_At)and fc.value.func.attr=="add_subparsers" and _i(fc.value.func.value,_N)else None)):(dp_.add(tn)if tn in sp_ else sp_.add(tn));cp_[tn]=sp.get(par,par);tr_b.add(id(n.value));sst.add(id(tgt));_reg_pfx(n.value,tn);(tr_b.add(id(fc.value))if _i(fc.value,_Ca)else None)
  _groot_n,_gpfx=(lambda nm:(lambda c:([c:=gp.get(c,c)for _ in range(4)],c)[1])(nm)),(lambda nm:(lambda c:next((pm[c]for _ in range(5)if c in pm or((c:=gp.get(c,c))and False)),_fs("-")))(nm));_groot,cp_,_ancs,pa_m,aid=(lambda c:_groot_n(_mi(c.func.value.id))if(_i(c.func,_At)and _i(c.func.value,_N))else None),{k:sp.get(v,v)for k,v in cp_.items()},(lambda nm:(lambda out,cur:([out.append(cur:=nxt)for _ in range(4)if(nxt:=cp_.get(cur))and nxt not in out],out)[1])([nm],nm)),{},{}
  for n in rnd:
   if _i(n,_Ca)and _i(n.func,_At)and n.func.attr in _PM:p_cs.append(n);((bp_:=True)if((po:=_groot(n))is None or len(n.args)>=2 or any(_i(a,_Sr)for a in n.args)or any(kw.arg in("namespace",None)for kw in n.keywords))else pp_.add(po))
   if _i(n,(_As,_AA))and _i(n.value,_Ca)and _i(n.value.func,_At)and n.value.func.attr in _PM:tr_c.add(id(n.value));ik,po_v,ts=n.value.func.attr in _KM,_groot(n.value),(n.targets if _i(n,_As)else[n.target]);((bp_:=True)if(len(ts)>1 or po_v is None)else None);[(((bp_:=True)if ik else(_p(pa_m,id(n),(_mi(t.id),po_v))if po_v else None))if _i(t,_N)else(((bp_:=True)if(not ik or len(t.elts)!=2 or not _i(t.elts[1],_N))else(_p(pa_m,id(n),(_mi(t.elts[0].id),po_v))if po_v else None))if(_i(n,_As)and _i(t,_Tu)and t.elts and _i(t.elts[0],_N))else(bp_:=True)))for t in ts]
   if _i(n,_Ca)and _i(n.func,_At)and n.func.attr=="add_argument":po_a=_groot(n);pfx_a=_gpfx(_mi(n.func.value.id))if(_i(n.func.value,_N)and po_a)else _fs("-");(ex_:=_ead(n,tx,esec,lidx,ssrt,pfx=pfx_a))and(_p(aid,id(n),len(fd)),fd.append((ex_[0],ex_[1],_sp_pos(n.lineno,n.col_offset),po_a)))
  if bp_ or not(pa_m and fd and pp_)or any(id(c)not in tr_c for c in p_cs):continue
  vv,vp,av,aa,sn,nv,rf,pf,ua,rs,bs,tf,es,ea,ef,sv_m,ml,lp_b,fn_b={},_dd(set),_dd(set),set(),set(),0,set(),set(),_dd(set),[],[],[],[],[],[],{},[],[64],[8];_ra=lambda fi,tr=True:(rf.add(fi),(rs[-1].append(fi)if(tr and rs)else None),([ua[a].add(fi)for a in _ancs(fd[fi][3])]if(fi not in pf and fd[fi][3])else None))if fi not in rf else None;_dr,_de=(lambda b,ki,dst:[(dst.update(bl_[p_:]),_p(b[7][ki],id(bl_),ln_))for bl_ in rs[b[0]:]if(p_:=b[7][ki].get(id(bl_),0))<(ln_:=len(bl_))]),(lambda r0,em,ec,t_:((d_:=em.setdefault(t_,set())),(c_:=ec.setdefault(t_,{})),[(d_.update(bl_[p_:]),_p(c_,id(bl_),ln_))for bl_ in rs[r0:]if(p_:=c_.get(id(bl_),0))<(ln_:=len(bl_))]));_ot=lambda o:next((_fs0.union(*(hi[6][t_][id(o)]for t_ in hi[1]if t_ in hi[6]and id(o)in hi[6][t_]))if hi is not o else o[1]for hi in reversed(ea)if hi is o or(hi[8]and hi[1])),o[1]);_ud,_ad=(lambda bu_:[((vv.pop(k,None)if old is None else _p(vv,k,old)),ml.append(k))for k,old in reversed(bu_)]),(lambda df_,ac,au:[(_p(ac,k,ac[k]+1),(au[k].update(v_)if v_ else None))for k,v_ in df_.items()])
  def _px(tfs_,xa=(),ur=True):
   nonlocal dyn,hc_
   if not tfs_ or not((es and len(tf)==es[-1][3])or tf):return
   em,ec,el,ep,r0,ie=(e[1],e[2],e[4],e[5],e[0],True)if(es and len(tf)==es[-1][3]and(e:=es[-1]))else((t:=tf[-1])[16],t[17],t[18],t[19],t[0],False)
   for t_,fs_,pr_ in tfs_:
    if t_ not in em and len(em)>=16:dyn=hc_=True;return
    (_de(r0,em,ec,t_)if ur else em.setdefault(t_,set()));(em[t_].update(fs_)if fs_ else None);(em[t_].update(xa)if xa else None);el.append(t_);[(o[5][3][t_].update(st_)if(not ie or len(es)==o[4])and len(tf)==o[3]else((d_:=ep.setdefault(t_,{})),d_.setdefault(id(o),set()).update(st_),((d_.setdefault(-id(o),set()).add(1))if(pr_ is None or -id(o)in pr_)else None)))for o in ea for st_ in((pr_.get(id(o),_ot(o))if pr_ is not None else _ot(o)),)]
  def _me(b,di,hi,ci):nonlocal dyn,hc_;dm,had,org=b[di],b[hi],b[12];[((dm.setdefault(k,set(org.get(k)or())if had else set())),((((dyn:=True),(hc_:=True))if len(u_:=dm[k]|cv_)>4 else _p(dm,k,u_))if(cv_:=vv.get(k))else None))for k in ml[b[ci]:]];b[ci],b[hi]=len(ml),True
  def _sr(rt_,*,reg=True,u_=None,mu_=None,mut=False,tb=None,fb=None,dp=0):
   nonlocal dyn,hc_
   if rt_ is None or dyn or(dp>48 and((dyn:=True),(hc_:=True))):return
   su,stk=([]if not mut else None),[(rt_,tb,fb)];au=su if su is not None else u_
   while stk and not dyn:
    x,td,fd_=stk.pop()
    while _i(x,_a.UnaryOp)and _i(x.op,_a.Not):x,td,fd_=x.operand,fd_,td
    if _i(x,tuple):(_sv(_mi(x[0].id),None,au,mu_)if _i(x[0],_N)else None);continue
    if _i(x,_SCOPES):continue
    (reg and(fi:=aid.get(id(x)))is not None and _ra(fi))
    if _i(x,_Ca)and _i(x.func,_At)and x.func.attr=="__getattribute__" and _i(x.func.value,_N)and(vs:=vv.get(_mi(x.func.value.id))):
     if len(x.args)==1 and not x.keywords and _i(x.args[0],_Co)and _i((anm:=x.args[0].value),str)and anm not in _DYN_AT:sn.add(id(x.func.value));sn.add(id(x.func));av[_md(anm)].update(vs)
     else:dyn=True;break
    elif _i(x,_At)and id(x)not in sn and _i(x.value,_N)and(vs:=vv.get(_mi(x.value.id))):
     if x.attr in _DYN_AT:dyn=True;break
     sn.add(id(x.value));(av[_mi(x.attr)].update(vs)if _i(x.ctx,_Ld)else None)
    elif _i(x,_a.AugAssign)and _i(x.target,_At)and _i(x.target.value,_N)and(vs:=vv.get(_mi(x.target.value.id))):av[_mi(x.target.attr)].update(vs)
    elif _i(x,_N)and _i(x.ctx,_Ld)and id(x)not in sn and vv.get(_mi(x.id)):dyn=True;break
    elif _i(x,_a.BoolOp):
     ia=_i(x.op,_a.And);scv,ctv,so,fo=(False,True,fd_,td)if ia else(True,False,td,fd_);ba,sa,sp,al,up=[],None,set(),True,True
     for v in x.values:
      if dyn:break
      m0=len(ba);tv,fv=set(),set();_sr(v,reg=reg,u_=(au if up else ba),mu_=mu_,mut=True,tb=tv,fb=fv,dp=dp+1);cv=_cb(v);sv_,cv_=(fv,tv)if ia else(tv,fv);(cv is not ctv and(((sp.update(k for k in sv_ if not vv.get(k)),(sa:={k for k in sv_ if vv.get(k)}))if sa is None else((not up and[(sp.add(k),sa.discard(k))for k,_ in ba[m0:]if k in sa and not vv.get(k)]),(sa:=sa&sv_))),(up:=False)))
      if cv is scv:al=False;break
      (not up and([_sv(k,None,ba,mu_)for k in cv_],(sa and[(sp.add(k),sa.discard(k))for k in cv_ if k in sa and not vv.get(k)])))
     fr=({k for k,_ in ba if not vv.get(k)}if al else None);_ud(ba);sall=(sa|sp)if sa is not None else set();(al and fo is not None and fo.update(fr));(sall and((so is not None and so.update(sall)),[_sv(k,None,au,mu_)for k in(sall if not al else(sall&fr))]))
    elif _i(x,_a.IfExp):
     ti_,fi_=set(),set();_sr(x.test,reg=reg,u_=au,mu_=mu_,mut=True,tb=ti_,fb=fi_,dp=dp+1);tvi=_cb(x.test)
     if tvi is not None:_sr(x.body if tvi else x.orelse,reg=reg,u_=au,mu_=mu_,mut=True,tb=td,fb=fd_,dp=dp+1)
     else:bt_i,bf_i,tbt,fbt,tbf,fbf=[],[],set(),set(),set(),set();[_sv(k,None,bt_i,mu_)for k in ti_];_sr(x.body,reg=reg,u_=bt_i,mu_=mu_,mut=True,tb=tbt,fb=fbt,dp=dp+1);db_={k for k,_ in bt_i if not vv.get(k)};_ud(bt_i);[_sv(k,None,bf_i,mu_)for k in fi_];_sr(x.orelse,reg=reg,u_=bf_i,mu_=mu_,mut=True,tb=tbf,fb=fbf,dp=dp+1);do_={k for k,_ in bf_i if not vv.get(k)};_ud(bf_i);btv,otv=_cb(x.body),_cb(x.orelse);bt_t,bt_f=(None if btv is False else(db_|tbt)),(None if btv is True else(db_|fbt));bo_t,bo_f=(None if otv is False else(do_|tbf)),(None if otv is True else(do_|fbf));[_sv(k,None,au,mu_)for k in(db_&do_)];(td is not None and td.update((bt_t&bo_t)if(bt_t is not None and bo_t is not None)else(bt_t if bt_t is not None else(bo_t or()))));(fd_ is not None and fd_.update((bt_f&bo_f)if(bt_f is not None and bo_f is not None)else(bt_f if bt_f is not None else(bo_f or()))))
    elif _i(x,_a.Compare)and len(x.comparators)==1 and _i(x.ops[0],(_a.Is,_a.IsNot))and((_i(x.left,_a.IfExp)and _i(x.comparators[0],_Co)and x.comparators[0].value is None)or(_i(x.comparators[0],_a.IfExp)and _i(x.left,_Co)and x.left.value is None)):
     ix_=x.left if _i(x.left,_a.IfExp)else x.comparators[0];isn=_i(x.ops[0],_a.IsNot);ti_,fi_=set(),set();_sr(ix_.test,reg=reg,u_=au,mu_=mu_,mut=True,tb=ti_,fb=fi_,dp=dp+1);tvi=_cb(ix_.test)
     if tvi is not None:_sr(ix_.body if tvi else ix_.orelse,reg=reg,u_=au,mu_=mu_,mut=True,dp=dp+1)
     else:bt_i,bf_i=[],[];[_sv(k,None,bt_i,mu_)for k in ti_];_sr(ix_.body,reg=reg,u_=bt_i,mu_=mu_,mut=True,dp=dp+1);db_={k for k,_ in bt_i if not vv.get(k)};_ud(bt_i);[_sv(k,None,bf_i,mu_)for k in fi_];_sr(ix_.orelse,reg=reg,u_=bf_i,mu_=mu_,mut=True,dp=dp+1);do_={k for k,_ in bf_i if not vv.get(k)};_ud(bf_i);[_sv(k,None,au,mu_)for k in(db_&do_)];bn_,on_=(_i(ix_.body,_Co)and ix_.body.value is None),(_i(ix_.orelse,_Co)and ix_.orelse.value is None);dst_=td if isn else fd_;(dst_ is not None and((not bn_ and on_ and dst_.update(db_))or(bn_ and not on_ and dst_.update(do_))))
    elif _i(x,_a.Compare)and len(x.comparators)>1:_sr(x.left,reg=reg,u_=au,mu_=mu_,mut=True,dp=dp+1);_sr(x.comparators[0],reg=reg,u_=au,mu_=mu_,mut=True,dp=dp+1);bc,df_=[],[True];next((None for j_,(op_,c)in enumerate(zip(x.ops,x.comparators))if((j_ and _sr(c,reg=reg,u_=(au if df_[0]else bc),mu_=mu_,mut=True,dp=dp+1)),((cv_:=_ccmp(op_,x.left if j_==0 else x.comparators[j_-1],c))is not True and df_[0]and _p(df_,0,False)),cv_ is False)[2]),None);(td is not None and td.update(k for k,_ in bc if not vv.get(k)));_ud(bc)
    else:stk.extend((((x.target,),None,None),(x.value,td,fd_))if _i(x,_a.NamedExpr)else(((e,None,None)for k,v in reversed(list(zip(x.keys,x.values)))for e in((v,k)if k is not None else(v,)))if _i(x,_a.Dict)else((ch,None,None)for ch in reversed(list(_ic(x))))))
   (su and _ud(su))
  _sv=lambda k,val,u,mu=None:None if(val is None and k not in vv)else((mu[k].update(val)if(val is not None and mu is not None)else None),(old:=vv.get(k)),(u.append((k,old))if u is not None else None),(vv.pop(k,None)if val is None else _p(vv,k,val)),ml.append(k),[b[12].setdefault(k,old)for b in bs])
  def _wm(ss,u=None,mu=None,oo=None):ou=[];r=_w1(ss,u,mu,ou);(ou and((oo is not None and not r and[_p(oo,id(o),(o,o[1],o[7]))for o,_,_ in ou]),[(_p(o,1,t1),_p(o,7,t7))for o,t1,t7 in reversed(ou)]));return r
  def _w1(ss,u,mu,ou):
   nonlocal dyn,nv,hc_
   def _rb(s2,m2=None):bu,oo=[],{};ex=_wm(s2,bu,m2 if m2 is not None else mu,oo);df={k:vv.get(k)for k,_ in bu};_ud(bu);return df,ex,oo
   def _ja(au,ac,nl,emu=None):nonlocal dyn,hc_;[(((dyn:=True),(hc_:=True))if len(v:=set(au.get(k,()))|(vv[k]if ac.get(k,0)<nl and k in vv else set())|(emu[k]if(emu and k in emu)else set()))>4 else _sv(k,v if v else None,u,mu))for k in((set(ac)|set(emu))if emu else set(ac))]
   _cbr,_cpf=(lambda ch,d:([(ch[1].get(k,0)<ch[3]and(cv:=vv.get(k))and ch[0][k].update(cv),(v and ch[0][k].update(v)),_p(ch[1],k,ch[3]+1))for k,v in d.items()],_p(ch,3,ch[3]+1))),(lambda ch,dt,bu:[(ch[1].get(k,0)<ch[3]and((cv:=vv.get(k))and ch[0][k].update(cv),_p(ch[1],k,ch[3])),_sv(k,v,bu,mu),ch[2].add(k))for k,v in dt.items()])
   def _cfn(ch,bu):nonlocal dyn,hc_;ks=ch[2]|set(ch[0])|set(ch[1]);[(ch[1].get(k,0)<ch[3]and(cv:=vv.get(k))and ch[0][k].update(cv))for k in ks];_ud(bu);[(((dyn:=True),(hc_:=True))if(v:=ch[0].get(k))and len(v)>4 else _sv(k,set(v)if v else None,u,mu))for k in ks]
   def _jo(oos,nl):
    if any(oos):ei={id(o)for o in ea};[(((u1:=set()),(u7:={}),[(u1.update(t1),[u7.setdefault(k7,set()).update(v7)for k7,v7 in t7.items()])for m_ in oos for t1,t7 in((m_[oi][1:]if oi in m_ else(o[1],o[7])),)],(nl>len(oos)and(u1.update(o[1]),[u7.setdefault(k7,set()).update(v7)for k7,v7 in o[7].items()])),(((ou.append((o,o[1],o[7])),_p(o,1,u1),_p(o,7,u7))if(u1:=_fs(u1))!=o[1]or u7!=o[7]else None))))for oi,o in{oi:v[0]for m_ in oos for oi,v in m_.items()if oi in ei}.items()]
   _mb=lambda dst,src:[(_p(dst,oi,(o,set(t1),{k:set(v)for k,v in t7.items()}))if oi not in dst else(dst[oi][1].update(t1),[dst[oi][2].setdefault(k,set()).update(v)for k,v in t7.items()]))for oi,(o,t1,t7)in src.items()];_co=lambda o:((t1:=_ot(o)),(o[7]if o is ea[-1]else({nt_:set().union(*(ea[-1][6][k_][id(o)]for k_ in os_))for nt_,os_ in ea[-1][7].items()}if(ea[-1][8]and ea[-1][7]and all(k_ in ea[-1][6]and id(o)in ea[-1][6][k_]and -id(o)not in ea[-1][6][k_]for os_ in ea[-1][7].values()for k_ in os_)and any(ea[-1][7].values()))else{k7:v7&t1 for k7,v7 in o[7].items()if not v7 or(v7&t1)})))
   for st in ss:
    if dyn:break
    if(pa:=pa_m.get(id(st)))is not None:_sr(st.value,u_=u,mu_=mu,mut=True);vn,po_v=pa;[pf.add(fi)for fi in ua.pop(po_v,())if fi in rf];[pf.update(fs_)for o in ea if(pm_:=o[0].get(po_v))is not None for t_ in _ot(o)if(fs_:=pm_.pop(t_,None))];sv_=sv_m[id(st)]if id(st)in sv_m else sv_m.setdefault(id(st),nv:=nv+1);[_sv(nm,None,u,mu)for t in(st.targets if _i(st,_As)else[st.target])for nm in _tn(t)if nm!=vn];_sv(vn,{sv_},u,mu);vp[sv_].add(po_v);aa.add(vn);(ev_an and _i(st,_AA)and _sr(st.annotation))
    elif _i(st,(_As,_AA))and _i(st.value,_N)and(vs:=vv.get(_mi(st.value.id)))and(ts:=st.targets if _i(st,_As)else[st.target])and all(_i(t,_N)for t in ts):sn.add(id(st.value));[(_sv(nt_,set(vs),u,mu),aa.add(nt_))for t in ts for nt_ in(_mi(t.id),)];(ev_an and _i(st,_AA)and _sr(st.annotation))
    elif _i(st,(_As,_AA,_a.Delete)):(_ga(st,"value",None)is not None and _sr(st.value,u_=u,mu_=mu,mut=True));[((_sr(t,u_=u,mu_=mu,mut=True)if not _i(t,_N)else None),([_sv(nm,None,u,mu)for nm in _tn(t)]if not(_i(st,_AA)and st.value is None)else None))for t in(st.targets if not _i(st,_AA)else[st.target])];(ev_an and _i(st,_AA)and _sr(st.annotation))
    elif _i(st,_a.Return):_sr(st,u_=u,mu_=mu,mut=True);(tf and(_dr(tf[-1],2,tf[-1][5]),_p(tf[-1],6,True),_p(tf[-1],15,tf[-1][15]+1),[o[5][2].update(st_)if len(tf)==o[3]else(tf[-1][20][2][id(o)].update(st_)if len(tf)>o[3]else None)for o in ea for st_ in(_ot(o),)]));return 1
    elif _i(st,_a.Raise):_sr(st,u_=u,mu_=mu,mut=True);bo=ea[-1]if(st.exc is None and ea and(not ef or len(ea)>ef[-1]))else None;rp=bo[7].items()if(bo is not None and bo[7])else((_ec(st.exc,xs),None),);_px([(nt_,(),{k_:v_ for o in ea for k_,v_ in(((id(o),set(os_)),)if(os_ is not None and bo is not None and o is bo)else(((id(o),set().union(*(bo[6][q_][id(o)]for q_ in os_ if q_ in bo[6]and id(o)in bo[6][q_]))),*((((-id(o),{1}),)if any(-id(o)in bo[6].get(q_,())for q_ in os_)else())))if(os_ is not None and bo is not None and bo[8]and any(q_ in bo[6]and id(o)in bo[6][q_]for q_ in os_))else((id(o),set(_ot(o))),(-id(o),{1}))))})for nt_,os_ in rp],ur=True);return 2
    elif _i(st,_a.Break):(bs and(_dr(b:=bs[-1],0,b[1]),_me(b,8,2,10),_p(b,13,b[13]+1),[o[5][0].update(st_)if len(bs)==o[2]else(b[20][0][id(o)].update(st_)if(len(bs)>o[2]and len(b)>20)else None)for o in ea for st_ in(_ot(o),)],_mb(b[21]if len(b)>20 else b[16],{id(o):(o,*_co(o))for o in ea if len(bs)>o[2]})));return 3
    elif _i(st,_a.Continue):(bs and(_dr(b:=bs[-1],1,b[3]),_me(b,9,4,11),_p(b,14,b[14]+1),[o[5][1].update(st_)if len(bs)==o[2]else(b[20][1][id(o)].update(st_)if(len(bs)>o[2]and len(b)>20)else None)for o in ea for st_ in(_ot(o),)]));return 4
    elif _i(st,_a.If):
     ch,cur,badd,hel,ek,oos,bue=[_dd(set),{},set(),0],st,[],False,1,[],[]
     while True:
      tb_,fb_=set(),set();(_sr(cur.test,u_=u,mu_=mu,mut=True,tb=tb_,fb=fb_)if cur is st else((bt:=[]),_sr(cur.test,u_=bt,mu_=mu,mut=True,tb=tb_,fb=fb_),(dt:={k:vv.get(k)for k,_ in bt}),_ud(bt),_cpf(ch,dt,bue)));tv=_cb(cur.test)
      if tv is not False:
       bl,but=[],[];rs.append(bl);[_sv(k,None,but,mu)for k in tb_];tdf={k:vv.get(k)for k,_ in but};df,ex,oo=_rb(cur.body);_ud(but);rs.pop();[rf.discard(fi)for fi in bl];(badd.extend(bl),(ek:=0),_cbr(ch,{**tdf,**df}if tdf else df),oos.append(oo))if not ex else(ek:=max(ek,ex)if ek else 0)
       if tv is True:hel=True;break
      (fb_ and _cpf(ch,{k:None for k in fb_},bue))
      if len(cur.orelse)==1 and _i(cur.orelse[0],_a.If):cur=cur.orelse[0]
      else:hel,bl2=bool(cur.orelse),[];rs.append(bl2);df2,ex2,oo2=_rb(cur.orelse)if cur.orelse else({},0,{});rs.pop();[rf.discard(fi)for fi in bl2];((badd.extend(bl2),(ek:=0),_cbr(ch,df2),oos.append(oo2))if not ex2 else(ek:=max(ek,ex2)if ek else 0));break
     if hel and ek:_ud(bue);return ek
     [_ra(fi)for fi in badd];((_cfn(ch,bue),_jo(oos,ch[3]))if ch[3]else _ud(bue))
    elif _i(st,(_a.With,_a.AsyncWith)):
     wm,bw,blw=_dd(set),[],[];rs.append(blw);[(_sr(it_.context_expr,u_=bw,mu_=wm,mut=True),((_sr(ov_,u_=bw,mu_=wm,mut=True)if not _i(ov_,_N)else None),[_sv(nm,None,bw,wm)for nm in _tn(ov_)])if(ov_:=it_.optional_vars)is not None else None)for it_ in st.items];exw=_wm(st.body,bw,wm);rs.pop();([rf.discard(fi)for fi in blw]if exw else(rs[-1].extend(blw)if rs else None));dfw={k:vv.get(k)for k,_ in bw};_ud(bw)
     if exw in(1,3,4)and _w_pure(st):return exw
     acw,cnw=_dd(set),_dd(int);_ad(dfw,cnw,acw);_ja(acw,cnw,2,wm)
    elif _i(st,_TRY_ST):
     if _TS and _i(st,_TS):dyn=True;break
     tm0=len(ml);sb=[len(rs),set(),False,set(),False,set(),False,[{},{},{}],{},{},tm0,tm0,{},0,0,0,{},{},[],{},[_dd(set),_dd(set),_dd(set)],{}]if st.finalbody else None;((bs.append(sb),tf.append(sb))if sb is not None else None);eh=[len(rs),{},{},len(tf),[],{}]if st.handlers else None;(es.append(eh)if eh is not None else None);tm,em_,au,ac,nl,adt,ek,blb,bub,oos,oob=_dd(set),_dd(set),_dd(set),_dd(int),0,set(),1,[],[],[],{};rs.append(blb);exb=_wm(st.body,bub,tm,oob);(es.pop()if eh is not None else None);(not exb and st.orelse and((svo:=[(o_,o_[1],o_[7])for o_,_,_ in oob.values()],[(_p(o_,1,t1),_p(o_,7,t7))for o_,t1,t7 in oob.values()],(ooe:={}),(exb:=_wm(st.orelse,bub,em_,ooe)),[(_p(o_,1,t1),_p(o_,7,t7))for o_,t1,t7 in svo],oob.update(ooe))if oob else(exb:=_wm(st.orelse,bub,em_,oob))));dfb={k:vv.get(k)for k,_ in bub};_ud(bub);rs.pop();[rf.discard(fi)for fi in blb];((nl:=nl+1),adt.update(blb),(ek:=0),_ad(dfb,ac,au),oos.append(oob))if not exb else(ek:=max(ek,exb))
     if st.handlers:
      prs,hu,hc,hm,nh,htu={k:vv.get(k)for k in tm},_dd(set),_dd(int),_dd(set),0,[];[(((dyn:=True),(hc_:=True))if len(ut:=vv.get(k,set())|v_)>4 else(_p(vv,k,ut),ml.append(k)))for k,v_ in tm.items()];bpo={};[[bpo.setdefault(a_,{}).setdefault(t_,set()).add(fi)for a_ in _ancs(fd[fi][3])]for t_,fs_ in eh[1].items()for fi in fs_ if fi not in pf and fd[fi][3]];lv,fl,ch={t_:{t_}for t_ in eh[1]},set(),set();okb=(not ef or len(ea)>ef[-1]);pb=_ptb(st.body,xs,okb and bool(ea and ea[-1][7]and None not in ea[-1][7]))and None not in eh[1];o=[bpo,_fs0,len(bs),len(tf),len(es),[set(),set(),set(),_dd(set)],eh[5],{},pb];ea.append(o)
      for h in st.handlers:
       if dyn:break
       ht=_ht(h,xs);mc=[ct_ for ct_ in lv if _em(ct_,ht)];mt=_fs0.union(*(lv[ct_]for ct_ in mc));cht=tuple(ch)if ch else()
       if ht==()or(ht is not None and cht and all(_s(c_,cht)for c_ in ht))or(pb and not mt):continue
       o[1]=_fs0;o[7]={};(h.type is not None and _sr(h.type,u_=htu,mu_=hm,mut=True));o[1]=mt;rm=_dd(set);[rm[nt_].update(lv[ct_])for ct_ in mc for nt_ in _nr(ct_,ht)];(not pb and[rm[nt_]for nt_ in _nr((_fs((_BE,)),_fs(ch),1),ht)])
       if len(rm)>16:dyn=hc_=True;break
       o[7]=dict(rm);blh,buh,ooh=[],[],{};rs.append(blh);(_sv(_mi(h.name),None,buh,hm)if h.name else None);exh=_wm(h.body,buh,hm,ooh);ooh.pop(id(o),None);dfh={k:vv.get(k)for k,_ in(*htu,*buh)};_ud(buh);rs.pop();[rf.discard(fi)for fi in blh];(((nh:=nh+1),adt.update(blh),fl.update(mt),(ek:=0),_ad(dfh,hc,hu),oos.append(ooh),(pb and exb!=0 and[((ht1:=_ot(o_)),(h7:={}),[([h7.setdefault(nt_,set()).update(set().union(*(eh[5][k_][id(o_)]for k_ in os_)))for nt_ in _nr(ct_,ht)]if all(k_ in eh[5]and id(o_)in eh[5][k_]and -id(o_)not in eh[5][k_]for k_ in os_)else[h7.setdefault(k7,set()).update(iv_)for k7,v7 in o_[7].items()if(iv_:=v7&ht1)or not v7])for ct_ in mc for os_ in(lv[ct_],)],(h7 and _p(ooh,id(o_),(o_,ooh[id(o_)][1]&ht1,{k7:v7&ht1 for k7,v7 in ooh[id(o_)][2].items()if not v7 or(v7&ht1)})if id(o_)in ooh else(o_,ht1,h7))))for o_ in ea[:-1]]))if not exh else(ek:=max(ek,exh)if ek else 0));nl_=_dd(set);[nl_[nt_].update(os_)for ct_,os_ in lv.items()for nt_ in _er(ct_,ht)];lv=nl_;(ch.update(ht)if ht is not None else None)
       if len(lv)>16:dyn=hc_=True;break
      ea.pop();[adt.update(eh[1].get(t_,()))for t_ in fl];(bs and([bs[-1][1].update(eh[1].get(t_,()))for t_ in o[5][0]],[bs[-1][3].update(eh[1].get(t_,()))for t_ in o[5][1]]));(tf and[tf[-1][5].update(eh[1].get(t_,()))for t_ in o[5][2]]);(o[5][3]and(te:=es[-1][1]if(es and len(tf)==es[-1][3])else(tf[-1][16]if tf else None))is not None and[te.setdefault(rt_,set()).update(eh[1].get(t_,()))for rt_,ss_ in o[5][3].items()for t_ in ss_]);_mp=lambda os_:{oi:set().union(*(eh[5][o_][oi]for o_ in os_ if o_ in eh[5]and oi in eh[5][o_]))for oi in{k_ for o_ in os_ for k_ in eh[5].get(o_,())}}or None
      (lv and _px([(ct_,set().union(*(eh[1][o_]for o_ in os_)),(_mp(os_)if pb else None))for ct_,os_ in lv.items()],ur=(sb is None)));_ud(htu);hent={k:vv.get(k)for k in(set(tm)|set(hc))};_ud(list(prs.items()));(nh and((nl:=nl+nh),[(_p(ac,k,ac[k]+nh),(au[k].update(hu[k])if k in hu else None),(au[k].update(hent[k])if(hc[k]<nh and hent[k])else None))for k in hent]));[tm[k].update(v_)for k,v_ in hm.items()]
     ((bs.pop(),tf.pop())if sb is not None else None);[tm[k].update(v_)for k,v_ in em_.items()];(mu is not None and[mu[k].update(v_)for k,v_ in tm.items()]);ksf=(set(ac)|set(tm)|set(sb[8])|set(sb[9]))if st.finalbody else set();prf={k:vv.get(k)for k in ksf};(nl and _ja(au,ac,nl));exf=0
     if not st.finalbody:[_ra(fi)for fi in adt]
     else:
      et=(es[-1][1],es[-1][4])if(es and len(tf)==es[-1][3])else((tf[-1][16],tf[-1][18])if tf else(None,None));fm,pbc,pcc,pc0,pc1,prc,pec=_dd(set),(bs[-1][13]if bs else 0),(bs[-1][14]if bs else 0),(bs[-1][10]if bs else 0),(bs[-1][11]if bs else 0),(tf[-1][15]if tf else 0),(len(et[1])if et[1]is not None else 0);alls=adt|sb[1]|sb[3]|sb[5]|(set().union(*sb[16].values())if sb[16]else set());fent=[fi for fi in alls if fi not in rf];[_ra(fi,False)for fi in fent]
      ftm,bkm,ctm=({k:vv.get(k,set())for k in ksf}if nl else None),({k:(sb[8][k]if k in sb[8]else(prf.get(k)or set()))for k in ksf}if sb[2]else None),({k:(sb[9][k]if k in sb[9]else(prf.get(k)or set()))for k in ksf}if sb[4]else None);exm={k:(prf.get(k)or set())|tm.get(k,set())|(ftm[k]if ftm else set())|(bkm[k]if bkm else set())|(ctm[k]if ctm else set())for k in ksf};((dyn:=True),(hc_:=True))if any(len(v_)>4 for v_ in exm.values())else None;fres,exk={},tuple((k,_fs(v_))for k,v_ in sorted(exm.items())if v_)
      def _ef(vm,ix=False):
       nonlocal hc_
       if(fk:=tuple((k,_fs(v_))for k,v_ in sorted(vm.items())if v_))in fres:return fres[fk]
       if not ix and fn_b[0]<=0:hc_=True;return fres[exk]
       (None if ix else fn_b.__setitem__(0,fn_b[0]-1));fs_,bu_,bl_=[],[],[];[_sv(k,v_ or None,fs_)for k,v_ in vm.items()if(v_ or None)!=vv.get(k)];rs.append(bl_);ef.append(len(ea));er=_wm(st.finalbody,bu_,fm);ef.pop();dr={k:vv.get(k)for k,_ in bu_};_ud(bu_);_ud(fs_);rs.pop();[rf.discard(fi)for fi in bl_];fres[fk]=(er,dr,bl_);return fres[fk]
      (exf,dfex,blex),(_,dfft,blft),(_,dfbk,blbk),(_,dfct,blct)=(_ef(exm,True)if not dyn else(0,{},[])),(_ef(ftm)if(not dyn and ftm is not None)else(0,{},[])),(_ef(bkm)if(not dyn and bkm is not None)else(0,{},[])),(_ef(ctm)if(not dyn and ctm is not None)else(0,{},[]));[rf.discard(fi)for fi in fent];(mu is not None and[mu[k].update(v_)for k,v_ in fm.items()]);fbrk,fcnt,fret=(bool(bs)and bs[-1][13]>pbc),(bool(bs)and bs[-1][14]>pcc),(bool(tf)and tf[-1][15]>prc)
      if bs:
       ob=bs[-1];(ob[1].update(alls)if fbrk else None);(ob[3].update(alls)if fcnt else None)
       if exf==0:
        def _pp(ai,hi,di,ci,ki,df_,bl_,cp):nonlocal dyn,hc_;_dr(ob,ki,ob[ai]);ob[ai].update(sb[ai]);ob[ai].update(bl_);tc=max(tm0,ob[ci]);[((vo:=(df_[k_]or set())if k_ in df_ else(sb[di][k_]if k_ in sb[di]else((prf[k_]if k_ in prf else vv.get(k_))or set()))),ob[di].setdefault(k_,set(ob[12].get(k_)or())if ob[hi]else set()),(((dyn:=True),(hc_:=True))if len(v_:=ob[di][k_]|vo)>4 else _p(ob[di],k_,v_)))for k_ in(set(ml[cp:tc])|set(sb[di])|set(df_))];ob[hi],ob[ci]=True,tc;[o[5][ki].update(st_)if len(bs)==o[2]else(ob[20][ki][id(o)].update(st_)if(len(bs)>o[2]and len(ob)>20)else None)for o in ea for st_ in(sb[20][ki].get(id(o),_ot(o)),)];(ki==0 and sb[21]and _mb(ob[21]if len(ob)>20 else ob[16],sb[21]))
        (_pp(1,2,8,10,0,dfbk,blbk,pc0),_p(ob,13,ob[13]+1))if sb[2]else None;(_pp(3,4,9,11,1,dfct,blct,pc1),_p(ob,14,ob[14]+1))if sb[4]else None
      if tf:ot=tf[-1];(ot[5].update(alls)if fret else None);((_dr(ot,2,ot[5]),ot[5].update(sb[5]),ot[5].update(blex),_p(ot,6,True),_p(ot,15,ot[15]+1),[o[5][2].update(st_)if len(tf)==o[3]else(ot[20][2][id(o)].update(st_)if len(tf)>o[3]else None)for o in ea for st_ in(sb[20][2].get(id(o),_ot(o)),)])if(exf==0 and sb[6])else None)
      (et[0]is not None and len(et[1])>pec and[et[0][t_].update(alls)for t_ in set(et[1][pec:])]);(exf==0 and sb[16]and _px([(t_,fs_,sb[19].get(t_))for t_,fs_ in sb[16].items()],xa=blex,ur=True));(exf==0 and nl and([_ra(fi)for fi in(adt|set(blft))],[_sv(k,v_,u,mu)for k,v_ in dfft.items()]))
     if exf or ek:return exf or ek
     (nl and _jo(oos,nl))
    elif _MATCH_ST and _i(st,_MATCH_ST):
     _sr(st.subject,u_=u,mu_=mu,mut=True);ch,adm,hir,ek,oos,bum=[_dd(set),{},set(),0],[],False,1,[],[]
     for cs in st.cases:
      blc,buc,ooc=[],[],{};rs.append(blc);pnds=[cs.pattern,*_ws(cs.pattern)];_sr(cs.pattern,reg=False);[_sv(_mi(nm),None,buc,mu)for n_ in pnds if _i(n_,_BIND_N)and _i((nm:=_bind_nm(n_)),str)];tbg,fbg=set(),set();(cs.guard is not None and _sr(cs.guard,u_=buc,mu_=mu,mut=True,tb=tbg,fb=fbg));gdf={k for k,_ in buc if not vv.get(k)}|fbg;gtv=(_cb(cs.guard)if cs.guard is not None else True);dfc=None;exc=1;(gtv is not False and([_sv(k,None,buc,mu)for k in tbg],(exc:=_wm(cs.body,buc,mu,ooc)),(dfc:={k:vv.get(k)for k,_ in buc})));_ud(buc);rs.pop();[rf.discard(fi)for fi in blc];(gtv is not False and(((adm.extend(blc),(ek:=0),_cbr(ch,dfc),oos.append(ooc))if not exc else(ek:=max(ek,exc)if ek else 0))))
      if _is_irref_p(cs.pattern):
       if gtv is True:hir=True;break
       _cpf(ch,{k:None for k in gdf},bum)
     if hir and ek:_ud(bum);return ek
     (not hir and((ek:=0),_cbr(ch,{}),oos.append({})));[_ra(fi)for fi in adm];((_cfn(ch,bum),_jo(oos,ch[3]))if ch[3]else _ud(bum))
    elif _i(st,_LOOP_ST):
     if(wtv:=(_cb(st.test)if _i(st,_Wh)else(False if(_i(st,_a.For)and _is_empty_iter(st.iter))else None)))is False:
      ((fb0_:=set(),_sr(st.test,u_=u,mu_=mu,mut=True,fb=fb0_),[_sv(k_,None,u,mu)for k_ in fb0_])if _i(st,_Wh)else None)
      if st.orelse and(exo:=_wm(st.orelse,u,mu,(oow:={}))):return exo
      (st.orelse and _jo([oow],1));continue
     (not _i(st,_Wh)and(_sr(st.iter,u_=u,mu_=mu,mut=True),(_i(st,_a.For)and _is_ne_iter(st.iter)and _i(st.target,_N)and _sv(_mi(st.target.id),None,u,mu))));iov,brf,itn={},set(),0
     while not dyn:
      bui,bub,blb,bll=[],[],[],[];[_sv(k_,u_,bui)for k_,u_ in iov.items()];m0=len(ml);rs.append(blb);[_ra(fi)for fi in brf];rs.append(bll);bk=[len(rs)-2,set(),False,set(),False,None,0,[{},{},{}],{},{},m0,m0,{},0,0,0,{}];bs.append(bk)
      (tb_:=set(),_sr(st.test,u_=bub,mu_=mu,mut=True,tb=tb_),[_sv(k,None,bub,mu)for k in tb_])if _i(st,_Wh)else((_sr(st.target,u_=bub,mu_=mu,mut=True)if not _i(st.target,_N)else None),[_sv(nm,None,bub)for nm in _tn(st.target)])
      exl=_wm(st.body,bub,mu);bs.pop();endk={k_:vv.get(k_)for k_ in bk[12]}if exl==0 else{};rs.pop();rs.pop();_ud(bub);_ud(bui);[rf.discard(fi)for fi in bll];[rf.discard(fi)for fi in blb];chg=False
      for k_ in(set(endk)|set(bk[9])):
       base=bk[12][k_]if k_ in bk[12]else(iov[k_]if k_ in iov else vv.get(k_))
       if len(v_:=(base or set())|(endk.get(k_)or set())|(bk[9].get(k_,set())if bk[4]else set()))>4:dyn=hc_=True;break
       (v_!=(base or set())and(_p(iov,k_,v_),(chg:=True)))
      if dyn or(((nbr:=(set(bll)if exl==0 else set())|bk[3])is not None)and not chg and nbr<=brf):break
      if itn>=16 or lp_b[0]<=0:dyn=hc_=True;break
      brf,itn=brf|nbr,itn+1;lp_b[0]-=1
     if dyn:break
     if wtv is True and not bk[2]:return exl if exl in(1,2)else 2
     iov_x=dict(iov);(wtv is not True and _i(st,_Wh)and((buw:=[]),(fbw_:=set()),[_sv(k_,u_,buw)for k_,u_ in iov.items()],_sr(st.test,reg=False,u_=buw,mu_=mu,mut=True,fb=fbw_),[_sv(k_,None,buw,mu)for k_ in fbw_],iov_x.update({k_:vv.get(k_)for k_,_ in buw}),_ud(buw)))
     def _mk(ks,f_):nonlocal dyn,hc_;[(((dyn:=True),(hc_:=True))if len(v_:=f_(k_,iov[k_]if k_ in iov else vv.get(k_)))>4 else _sv(k_,v_ or None,u,mu))for k_ in ks]
     if wtv is True:[_ra(fi)for fi in bk[1]];[_sv(k_,(bk[8][k_]if k_ in bk[8]else iov[k_])or None,u,mu)for k_ in(set(iov)|set(bk[8]))];(bk[16]and _jo([{oi:(o,_fs(t1),t7)for oi,(o,t1,t7)in bk[16].items()}],1))
     elif st.orelse and not bk[2]:
      [_ra(fi)for fi in brf];[_sv(k_,u_,u,mu)for k_,u_ in iov_x.items()]
      if exo:=_wm(st.orelse,u,mu,(oow:={})):return exo
      _jo([oow],1)
     elif st.orelse:
      buo,blo=[],[];rs.append(blo);[_ra(fi)for fi in brf if fi not in rf];[_sv(k_,u_,buo)for k_,u_ in iov_x.items()];exo=_wm(st.orelse,buo,mu);dfo={k_:vv.get(k_)for k_,_ in buo};rs.pop();_ud(buo);[rf.discard(fi)for fi in blo]
      if exo!=0:[_ra(fi)for fi in bk[1]];[_sv(k_,(bk[8][k_]if k_ in bk[8]else iov[k_])or None,u,mu)for k_ in(set(iov)|set(bk[8]))];(bk[16]and _jo([{oi:(o,_fs(t1),t7)for oi,(o,t1,t7)in bk[16].items()}],1))
      else:[_ra(fi)for fi in(bk[1]|brf|set(blo))];_mk(set(iov_x)|set(bk[8])|set(dfo),lambda k_,c_:(bk[8][k_]if k_ in bk[8]else(c_ or set()))|((dfo[k_]or set())if k_ in dfo else((iov_x[k_]or set())if k_ in iov_x else(c_ or set()))))
     else:[_ra(fi)for fi in(bk[1]|brf)];_mk(set(iov_x)|set(bk[8]),lambda k_,c_:((iov_x[k_]or set())if k_ in iov_x else(c_ or set()))|(bk[8][k_]if(bk[2]and k_ in bk[8])else((c_ or set())if bk[2]else set())))
    elif not _i(st,_SCOPES):_sr(st,u_=u,mu_=mu,mut=True)
   return 0
  _wm(fn.body);gn_=("locals","vars","globals")if is_m else("locals","vars");gl_nl={_mi(nm)for n in snds if _i(n,(_a.Global,_a.Nonlocal))for nm in n.names};gl_o={_mb(nm)for n in snds if _i(n,_a.Global)for nm in n.names};gl_b=gl_o|{_mb(nm)for n in snds if _i(n,_a.Nonlocal)for nm in n.names};fl_b=({_mb(nm)for nm in _fn_param_names(fn.args)}|{_mb(n.id)for n in snds if _i(n,_N)and _i(n.ctx,_St)}|{_mb(n.name)for n in subs if _i(n,(_Fn,_AFn,_Cl))}|{_mb(n.name.id)for n in subs if _TA and _i(n,_TA)and _i(n.name,_N)}|{_mb(nm)for n in snds if _i(n,_BIND_N)and _i((nm:=_bind_nm(n)),str)}|{_mb(a.asname or a.name.split(".")[0])for n in snds if _i(n,(_Im,_IF))for a in n.names if a.name!="*"})-gl_b;bi_b=[bool(not is_m and m_bud)];fb_,efdm=(None,None)if is_m else(_rfb(fn,mod_bm,fn_cls,rfb_c,bi_b,fut_ann)if _rfb else((*mod_bm,fc_,None),fdm_));l_e=({k:1 for k in gn_}if is_m else{});dbi,*l_bi=_collect_bi(fn.body,l_e,chk_dyn=True,mi=_mb,gn=gn_,locs=()if is_m else fl_b,dmap=efdm,fb=fb_,globs=gl_o,bud=bi_b,ev_an=ev_an,fut_ann=fut_ann);g_bi=(({**{"globals":1},**gr_[1]},*gr_[2:])if(is_m and rsb and(gr_:=_collect_bi(fn.body,{"globals":1},chk_dyn=False,mi=_mb,gn=("globals",),bud=bi_b,ev_an=ev_an,fut_ann=fut_ann)))else None);dyn=dyn or dbi or bi_b[0];fs0,fpriv,dsub=_nested_free(rsb,tuple(l_bi),g_bi,cls_info=ci_,fb=fb_,bud=bi_b,fut_ann=fut_ann);fsub={_mi(nm)for nm in fs0};((hc_ or bi_b[0])and notes is not None and notes.append(f"{rel}: unused-argparse static analysis hit precision budget in `{_disp_id(fn.name)}()` (skipped/degraded conservatively)"))
  all_p=pp_|set(cp_)|set(cp_.values())|set(sp.values())|{po for*_,po in fd if po};own,lp_={**{p:p for p in all_p},**{g:_groot_n(g)for g in gp},**{s:_groot_n(par)for s,par in sp.items()}},(ctp|set(gp)|set(sp)|set(cp_));(fpriv and _mpt and fsub.update(_mpt(fpriv,cls_n,aa|set(own))))
  if dyn or dsub or(aa&(gl_nl|fsub)):continue
  sc_=tr_c|tr_b|{id(n.value)for n in rnd if _i(n,_a.Expr)and _i(n.value,_Ca)};pcid={id(n.func.value)for n in rnd if _i(n,_Ca)and id(n)in sc_ and _i(n.func,_At)and _i(n.func.value,_N)and(vn:=_mi(n.func.value.id))in own and((vn in all_p)or(vn in sp and n.func.attr=="add_parser")or(vn in gp and(n.func.attr=="add_argument" or n.func.attr in _GM)))}
  dp_|={_mi(n.id)for n in rnd if _i(n,_N)and _i(n.ctx,_St)and id(n)not in sst}|{_mi(nm)for nm in _fn_param_names(fn.args)}|gl_nl|fsub|{_mi(nm)for n in rnd if _i(n,_BIND_N)and _i((nm:=_bind_nm(n)),str)}|{_mi(a.asname or a.name.split(".")[0])for n in rnd if _i(n,(_Im,_IF))for a in n.names if a.name!="*"}|{_mi(n.name)for n in rsb if _i(n,(_Fn,_AFn,_Cl))}|{_mi(n.name.id)for n in rsb if _TA and _i(n,_TA)and _i(n.name,_N)}
  ep_,dfn,upa={own[kn]for n in rnd if _i(n,_N)and(kn:=_mi(n.id))in own and _i(n.ctx,_Ld)and id(n)not in pcid}|{own[k]for k in own if k not in lp_ or k in dp_},_disp_id(fn.name),{(p,d)for d,vs in av.items()for v in vs for p in vp[v]}
  [conf.append(_f("UNUSED-ARGPARSE-FLAG",rel,ln,f"CLI flag destination `{'<REDACTED_SECRET>' if is_sec_d else _cap_id(dest)}` is parsed by argparse in `{dfn}()` but never read"))for fi,(dest,is_sec_d,ln,po)in enumerate(fd)if fi in pf and po and(anc:=_ancs(po))and any(a in pp_ for a in anc)and not any(a in ep_ for a in anc)and not any((a,_md(dest))in upa for a in anc)]
 return conf
