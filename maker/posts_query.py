"""Buffer's Query.posts shape, read from the schema at runtime (same approach as mrknowitall-media)."""
import json

import requests

API = "https://api.buffer.com"
NODE = "id channelId channelService status text dueAt sentAt externalLink metrics { type value unit }"
_cache = {}


def gql(key, query, variables=None):
    d = requests.post(API, json={"query": query, "variables": variables or {}},
                      headers={"Authorization": f"Bearer {key}"}, timeout=90).json()
    if d.get("errors"):
        raise RuntimeError(json.dumps(d["errors"])[:600])
    return d["data"]


def _query(key):
    if key in _cache:
        return _cache[key]
    q = gql(key, """query { __type(name: "Query") { fields { name args { name }
                 type { name kind ofType { name kind ofType { name kind } } } } } }""")
    f = next(x for x in q["__type"]["fields"] if x["name"] == "posts")
    t = f["type"]
    while t.get("ofType") and not t.get("name"):
        t = t["ofType"]
    rt = gql(key, 'query($n: String!) { __type(name: $n) { fields { name } } }', {"n": t["name"]})["__type"]
    names = {x["name"] for x in (rt or {}).get("fields") or []}
    first = ", first: 100" if "first" in {a["name"] for a in f["args"]} else ""
    if "edges" in names:
        res = ("query($input: PostsInput!) { posts(input: $input%s) { edges { node { %s } } } }" % (first, NODE),
               lambda d: [e["node"] for e in d["edges"]])
    elif "nodes" in names:
        res = ("query($input: PostsInput!) { posts(input: $input%s) { nodes { %s } } }" % (first, NODE),
               lambda d: d["nodes"])
    else:
        res = ("query($input: PostsInput!) { posts(input: $input%s) { %s } }" % (first, NODE), lambda d: d)
    _cache[key] = res
    return res


def list_posts(key, org_id, statuses):
    query, pick = _query(key)
    return pick(gql(key, query, {"input": {"organizationId": org_id, "filter": {"status": statuses}}})["posts"])
