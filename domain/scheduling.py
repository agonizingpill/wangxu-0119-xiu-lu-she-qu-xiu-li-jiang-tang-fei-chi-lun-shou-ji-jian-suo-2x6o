"""Match concurrent repair lessons to released notebooks and lend specimens per teaching slot."""
from itertools import product

from domain import discovery, input as parse, notebooks, specimens
from runtime.errors import BusinessError

MAX_PER_LESSON=40
MAX_NODES=200000


def advice_record(conn,key):
    return parse.one(conn.execute("SELECT * FROM lesson_advice WHERE id=?",(key,)),"lesson recommendation")


def plan_record(conn,key):
    return parse.one(conn.execute("SELECT * FROM lesson_plans WHERE code=?",(key,)),"lesson plan")


def active_loans(conn,slot):
    """Specimens promised or lent to a booked classroom in this slot."""
    return {row["serial"] for row in conn.execute(
        "SELECT serial FROM lesson_loans WHERE slot=? AND state IN('pending','received')",(slot,)
    )}


def read_lessons(body):
    """A classroom needs a released search receipt, a time budget and its mandatory themes."""
    lessons=body["lessons"]
    if not isinstance(lessons,list) or not 1<=len(lessons)<=40:
        raise BusinessError("A lesson recommendation needs one to forty classrooms",400)
    clean=[]
    seen=set()
    for item in lessons:
        if not isinstance(item,dict):
            raise BusinessError("Each classroom must be an object",400)
        name=parse.code(item["lesson"],"lesson")
        if name in seen:
            raise BusinessError("Duplicate classroom in lesson recommendation",400)
        seen.add(name)
        mode=item["mode"]
        if mode not in ("view","touch"):
            raise BusinessError("Unknown classroom handling mode",400)
        themes=item["themes"]
        if not isinstance(themes,list) or not 1<=len(themes)<=6:
            raise BusinessError("Each classroom declares one to six required themes",400)
        required=[parse.code(value,"teaching theme") for value in themes]
        if len(set(required))!=len(required):
            raise BusinessError("Repeated required theme in classroom",400)
        search=None
        if item.get("search") is not None:
            search=parse.whole(item["search"],"discovery receipt",1,10**9)
        query=None
        if item.get("query") is not None:
            query=discovery.Query.read({"query":item["query"],"contact":mode=="touch"})
        if search is not None and query is not None:
            raise BusinessError("Choose either search terms or a discovery receipt for a classroom",400)
        if search is None and query is None:
            raise BusinessError("Each classroom needs search terms or a discovery receipt",400)
        clean.append({"lesson":name,"search":search,"query":query,"mode":mode,
                      "minutes":parse.whole(item["minutes"],"lesson time",1,100),"themes":required})
    return clean


def candidates(conn,lesson,contact,excluded):
    """Usable hits of the classroom's own search, grouped by theme and best first."""
    active=discovery.current(conn)
    if lesson["query"] is not None:
        hits=discovery.rank(conn,active["code"],lesson["query"])
        ranked=[{"entry":row["entry"],"score":row["relevance"],"specimen_revision":row["revision"]}
                for row in hits]
    else:
        record=parse.one(conn.execute("SELECT * FROM searches WHERE id=?",(lesson["search"],)),
                         "discovery receipt")
        if record["edition"]!=active["code"]:
            raise BusinessError("Lesson matching needs the currently released search")
        if contact and not record["contact"]:
            raise BusinessError("A touch lesson needs a touch-scoped search receipt")
        ranked=conn.execute("SELECT entry,score,specimen_revision FROM search_hits WHERE search=? ORDER BY rank",
                            (record["id"],)).fetchall()
    grouped={}
    for hit in ranked:
        note=notebooks.row(conn,hit["entry"])
        physical=specimens.get(conn,note["specimen"])
        if physical["revision"]!=hit["specimen_revision"] or not specimens.allows(physical,contact):
            continue
        if not notebooks.indexable(conn,note) or physical["serial"] in excluded:
            continue
        grouped.setdefault(note["theme"],[]).append({
            "entry":note["id"],"serial":physical["serial"],"revision":physical["revision"],
            "theme":note["theme"],"notebook":note["notebook"],"version":note["version"],
            "line":note["source_line"],"excerpt":note["excerpt"],
            "minutes":note["minutes"],"relevance":hit["score"],
        })
    for rows in grouped.values():
        rows.sort(key=lambda row:(-row["relevance"],row["serial"],row["notebook"]))
    return grouped


def alternatives(lesson,grouped,limit):
    """Every way a classroom can cover its mandatory themes with distinct specimens."""
    usable={theme:grouped[theme] for theme in lesson["themes"] if theme in grouped}
    if len(usable)!=len(lesson["themes"]):
        return []
    found=[]
    for combination in product(*(usable[theme] for theme in lesson["themes"])):
        serials=[row["serial"] for row in combination]
        if len(set(serials))!=len(serials):
            continue
        if sum(row["minutes"] for row in combination)>limit:
            continue
        found.append(list(combination))
    found.sort(key=lambda rows:(-sum(row["relevance"] for row in rows),[r["serial"] for r in rows]))
    return found


def greedy(lessons,options,order):
    """A quick lower bound so the exact search can prune and bail out deterministically."""
    assignment={}
    used=set()
    for name in order:
        for rows in options[name]:
            serials={row["serial"] for row in rows}
            if not serials & used:
                assignment[name]=rows
                used |= serials
                break
    return assignment


def seat(lessons,grouped):
    """Maximize seated classrooms, then total matching score; ties break deterministically."""
    options={lesson["lesson"]:alternatives(lesson,grouped[lesson["lesson"]],lesson["minutes"])[:MAX_PER_LESSON]
             for lesson in lessons}
    order=sorted((lesson["lesson"] for lesson in lessons),
                 key=lambda name:(len(options[name]),name))
    seed=greedy(lessons,options,order)
    best=[(len(seed),sum(row["relevance"] for rows in seed.values() for row in rows),
           {name:list(rows) for name,rows in seed.items()} if seed else None)]
    budget=[MAX_NODES]

    def explore(index,used,assignment,total):
        if budget[0]<=0:
            return
        budget[0]-=1
        if index==len(order):
            if len(assignment)>best[0][0] or (len(assignment)==best[0][0] and total>best[0][1]):
                best[0]=(len(assignment),total,{name:list(rows) for name,rows in assignment.items()})
            return
        if len(assignment)+len(order)-index<best[0][0]:
            return
        name=order[index]
        for rows in options[name]:
            serials={row["serial"] for row in rows}
            if serials & used:
                continue
            assignment[name]=rows
            explore(index+1,used|serials,assignment,total+sum(row["relevance"] for row in rows))
            del assignment[name]
        explore(index+1,used,assignment,total)

    explore(0,set(),{},0.0)
    return best[0][2] or {}


def why_unplaced(lesson,grouped):
    missing=[theme for theme in lesson["themes"] if theme not in grouped[lesson["lesson"]]]
    if missing:
        return "required themes lack a matching notebook",missing
    return "no free specimen or remaining lesson time for the required themes",[]


def resolve(conn,slot,lessons):
    excluded=active_loans(conn,slot)
    grouped={lesson["lesson"]:candidates(conn,lesson,lesson["mode"]=="touch",excluded) for lesson in lessons}
    assigned=seat(lessons,grouped)
    placed=[]
    unplaced=[]
    for lesson in lessons:
        rows=assigned.get(lesson["lesson"])
        if rows is None:
            reason,missing=why_unplaced(lesson,grouped)
            unplaced.append({"lesson":lesson["lesson"],"themes":lesson["themes"],
                             "reason":reason,"missing_themes":missing})
        else:
            placed.append({"lesson":lesson["lesson"],"themes":lesson["themes"],"evidence":rows,
                           "minutes":sum(row["minutes"] for row in rows),
                           "score":round(sum(row["relevance"] for row in rows),7)})
    return placed,unplaced,assigned,excluded


def primary(recognition,placed,unplaced,excluded,state):
    return {"recommendation":recognition["id"],"slot":recognition["slot"],
            "instructor":recognition["instructor"],"state":state,"edition":recognition["edition"],
            "generation":recognition["generation"],"avoided":sorted(excluded),
            "placed":placed,"unplaced":unplaced,
            "placed_count":len(placed),"total":len(placed)+len(unplaced)}


def recommend(conn,body,_role):
    """Advise without reserving anything, skipping specimens already lent by another class."""
    slot=parse.code(body["slot"],"teaching slot")
    instructor=parse.text(body["instructor"],"instructor",60)
    lessons=read_lessons(body)
    placed,unplaced,assigned,excluded=resolve(conn,slot,lessons)
    active=discovery.current(conn)
    identifier=conn.execute(
        "INSERT INTO lesson_advice(slot,instructor,state,edition,generation) VALUES(?,?, 'open',?,?)",
        (slot,instructor,active["code"],active["generation"]),
    ).lastrowid
    recognition={"id":identifier,"slot":slot,"instructor":instructor,
                 "edition":active["code"],"generation":active["generation"]}
    for lesson in lessons:
        rows=assigned.get(lesson["lesson"])
        reason=next((item["reason"] for item in unplaced if item["lesson"]==lesson["lesson"]),None)
        conn.execute("INSERT INTO advice_requests VALUES(?,?,?,?,?,?,?,?,?)",
                     (identifier,lesson["lesson"]," ".join(lesson["query"].words) if lesson["query"] else None,
                      lesson["search"],lesson["mode"],lesson["minutes"],
                      ",".join(lesson["themes"]),
                      round(sum(row["relevance"] for row in rows),7) if rows else None,reason))
        conn.executemany("INSERT INTO advice_assignments VALUES(?,?,?,?,?,?,?)",
                         [(identifier,lesson["lesson"],row["entry"],row["serial"],row["revision"],
                           row["theme"],row["relevance"]) for row in rows or []])
    return primary(recognition,placed,unplaced,excluded,"open")


def review(conn,body,_role):
    """Re-run a stored recommendation against today's loans and currently released edition."""
    record=advice_record(conn,parse.whole(body["recommendation"],"lesson recommendation",1,10**9))
    lessons=[]
    for request in conn.execute("SELECT * FROM advice_requests WHERE advice=? ORDER BY lesson",(record["id"],)):
        query=discovery.Query.read({"query":request["query"],"contact":request["mode"]=="touch"}) \
            if request["query"] else None
        lessons.append({"lesson":request["lesson"],"search":request["search"],"query":query,
                        "mode":request["mode"],"minutes":request["minutes"],
                        "themes":request["themes"].split(",")})
    placed,unplaced,_,excluded=resolve(conn,record["slot"],lessons)
    return primary(record,placed,unplaced,excluded,"adopted" if record["state"]=="adopted" else "open")


def adopt(conn,body,_role):
    """Claim the recommended specimens; if any is already lent, the whole plan is rejected."""
    record=advice_record(conn,parse.whole(body["recommendation"],"lesson recommendation",1,10**9))
    code=parse.code(body["plan"],"lesson plan")
    existing=conn.execute("SELECT advice FROM lesson_plans WHERE code=?",(code,)).fetchone()
    if existing:
        if existing["advice"]==record["id"]:
            return plan(conn,{"plan":code},_role)
        raise BusinessError("A lesson plan with that mark already exists")
    if record["state"]!="open":
        raise BusinessError("This recommendation is no longer open")
    active=discovery.current(conn)
    assigned=conn.execute("SELECT lesson,serial,entry,specimen_revision FROM advice_assignments "
                          "WHERE advice=? ORDER BY lesson",(record["id"],)).fetchall()
    if not assigned:
        raise BusinessError("The recommendation seats no classroom to equip",409)
    if record["edition"]!=active["code"]:
        raise BusinessError("The recommendation was built on an older search edition")
    for row in assigned:
        note=notebooks.row(conn,row["entry"])
        physical=specimens.get(conn,note["specimen"])
        if physical["revision"]!=row["specimen_revision"] or not notebooks.indexable(conn,note):
            raise BusinessError("Recommended notebook or conservation revision has changed")
    clashes=sorted({row["serial"] for row in assigned} & active_loans(conn,record["slot"]))
    if clashes:
        raise BusinessError(f"Specimens already lent to another classroom: {', '.join(clashes)}")
    lesson_of={row["serial"]:row["lesson"] for row in assigned}
    conn.execute("INSERT INTO lesson_plans(code,advice,slot,instructor,state) VALUES(?,?,?,?,'booked')",
                 (code,record["id"],record["slot"],record["instructor"]))
    conn.executemany("INSERT INTO lesson_loans VALUES(?,?,?,?,?, 'pending',NULL)",
                     [(code,record["slot"],lesson_of[row["serial"]],row["serial"],row["entry"])
                      for row in assigned])
    conn.execute("UPDATE lesson_advice SET state='adopted' WHERE id=?",(record["id"],))
    return plan(conn,{"plan":code},_role)


def plan(conn,body,_role):
    """Show every classroom's allocated notebooks and the ones that could not be seated."""
    record=plan_record(conn,body["plan"])
    loans=conn.execute("SELECT lesson,serial,entry,state,receipt FROM lesson_loans WHERE plan=? ORDER BY serial",
                       (record["code"],)).fetchall()
    placed=[]
    unplaced=[]
    for request in conn.execute("SELECT * FROM advice_requests WHERE advice=? ORDER BY lesson",(record["advice"],)):
        rows=conn.execute(
            "SELECT entry,serial,theme,relevance FROM advice_assignments WHERE advice=? AND lesson=? ORDER BY entry",
            (record["advice"],request["lesson"]),
        ).fetchall()
        item={"lesson":request["lesson"],"themes":request["themes"].split(","),"mode":request["mode"],
              "minutes":request["minutes"],"query":request["query"]}
        if rows:
            item["evidence"]=[dict(row) for row in rows]
            item["score"]=request["score"]
            placed.append(item)
        else:
            item["reason"]=request["blocked_because"]
            unplaced.append(item)
    return {"plan":record["code"],"slot":record["slot"],"instructor":record["instructor"],
            "state":record["state"],"recommendation":record["advice"],
            "placed":placed,"unplaced":unplaced,"loans":[dict(row) for row in loans]}


def receipt(conn,body,_role):
    """A repeated loan receipt returns the stored state instead of lending the piece twice."""
    record=plan_record(conn,body["plan"])
    serial=parse.code(body["specimen"],"specimen")
    code=parse.code(body["receipt"],"loan receipt")
    loan=conn.execute("SELECT * FROM lesson_loans WHERE plan=? AND serial=?",
                      (record["code"],serial)).fetchone()
    if loan is None:
        raise BusinessError("Specimen is not lent by this lesson plan",404)
    if record["state"]!="booked":
        raise BusinessError("Loan receipts apply only to a booked plan")
    if loan["state"]=="received":
        if loan["receipt"]!=code:
            raise BusinessError("Loan already carries a different receipt")
        return plan(conn,{"plan":record["code"]},_role)
    conn.execute("UPDATE lesson_loans SET state='received',receipt=? WHERE plan=? AND serial=?",
                 (code,record["code"],serial))
    return plan(conn,{"plan":record["code"]},_role)


def cancel(conn,body,_role):
    record=plan_record(conn,body["plan"])
    if record["state"]=="cancelled":
        return plan(conn,{"plan":record["code"]},_role)
    conn.execute("UPDATE lesson_plans SET state='cancelled' WHERE code=?",(record["code"],))
    conn.execute("UPDATE lesson_loans SET state='released' WHERE plan=?",(record["code"],))
    conn.execute("UPDATE lesson_advice SET state='open' WHERE id=?",(record["advice"],))
    return plan(conn,{"plan":record["code"]},_role)
