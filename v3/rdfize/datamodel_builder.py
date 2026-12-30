import os
import re
import sys
import datetime
from optparse import OptionParser
import json
from SPARQLWrapper import SPARQLWrapper, JSON
from model_counts import Triples, RDF_TYPE


# - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
def log_it(*things, duration_since=None):
# - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    t1 = datetime.datetime.now()
    now = t1.isoformat().replace('T',' ')[:23]
    pid = "[" + str(os.getpid()) + "]"
    if duration_since is not None:
        duration = round((t1 - duration_since).total_seconds(),3)
        print(now, pid, *things, "duration", duration, flush=True)
    else:
        print(now, pid, *things, flush=True)



#-------------------------------------------------
class EndpointClient:
#-------------------------------------------------

    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def __init__(self, server_url):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        self.server_url = server_url
        self.endpoint = SPARQLWrapper(server_url)

    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def run_query(self, query):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        t0 = datetime.datetime.now()
        try:
            self.endpoint.setQuery(query)
            self.endpoint.setMethod("POST")
            self.endpoint.setReturnFormat(JSON)
            response = self.endpoint.query().convert()
            duration = round((datetime.datetime.now()-t0).total_seconds(),3)
            response["duration"] = duration
            response["rows"] = len(response.get("results").get("bindings"))
            response["success"] = True
            return response
        except Exception as e:
            typ, msg, _ = sys.exc_info()
            duration = round((datetime.datetime.now()-t0).total_seconds(),3)
            return {"success" : False, "duration" : duration, "rows": 0, "error_type": typ.__name__, "error_msg": str(msg).replace('\\n','\n')}



#-------------------------------------------------
class DataModelBuilder:
#-------------------------------------------------

    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def __init__(self, sparql_service, engine=None):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        # qlever by default, an unknown value fails rather than querying the wrong way
        engine = engine or os.getenv("SIBILS_SPARQL_ENGINE") or "qlever"
        if engine not in ("virtuoso", "qlever"):
            raise ValueError(f"SIBILS_SPARQL_ENGINE must be virtuoso or qlever, got: {engine!r}")
        self.url2pfx = dict()
        self.pfx2url = dict()
        self.client = EndpointClient(sparql_service)

        self.class_def_query = """
            # CAUTION: we remove subjects that are blank nodes !

            PREFIX owl: <http://www.w3.org/2002/07/owl#>
            select * where {
            {   select distinct ?subj where {
                values ?kind { owl:Class }
                ?subj a ?kind .
                filter (! strstarts(str(?subj), str(owl:)) && ! isBlank(?subj))
                }
            }
            ?subj ?prop ?obj .
            }
            order by ?subj ?prop ?obj
        """
        
        self.prop_def_query = """
            # CAUTION: blank nodes in range & domain objects

            PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
            PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
            PREFIX owl: <http://www.w3.org/2002/07/owl#>
            select ?subj ?prop ?obj where {
                {   select distinct ?subj where {
                    values ?kind { rdf:Property owl:DatatypeProperty owl:ObjectProperty owl:AnnotationProperty owl:OntologyProperty }
                    ?subj a ?kind .
                    filter (! strstarts(str(?subj), str(owl:)) && ! strstarts(str(?subj), str(rdfs:)))
                    }
                }
                ?subj ?prop ?obj .
            }
            order by ?subj ?prop ?obj        
        """

        self.class_prop_query = """
            select ?property where { ?s a <$class_long_IRI> . ?s ?property ?o }
            group by ?property
            order by ?property
        """

        # One query per property of a class: a single query over all the properties
        # of the biggest classes needs more memory than QLever is given.
        #
        # The query forms depend on the engine:
        # - QLever needs the aggregate first: the outer query then sees one row per
        #   distinct value instead of one row per triple, otherwise it runs out of memory
        # - Virtuoso needs the plain form: it silently returns too low counts for the
        #   aggregate first form, i.e. 52,001,528 instead of 115,333,426 for oa:hasTarget
        def type_count_query(pattern, node, fallback="xsd:anyURI"):
            if engine == "qlever":
                where = f"""{{ select ?{node} (count(*) as ?n) where {{ {pattern} }} group by ?{node} }}"""
                total = "sum(?n)"
            else:
                where = pattern
                total = "count(*)"
            return f"""
            PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>
            select ?node_type ({total} as ?triple_count) where {{
            {where}
            optional {{?{node} a ?{node}_class }}
            bind(coalesce(?{node}_class, datatype(?{node}), {fallback}) as ?node_type)
            }}
            group by ?node_type
            order by ?node_type
            """

        self.class_use_query = type_count_query("?s a <$class_long_IRI> . ?s <$prop_long_IRI> ?o", "o")

        # /describe/model: the same counts for every class found in the data, with the
        # types of the original query (object class, else datatype, else "IRI")
        self.data_class_query = """
            select ?subject_class where { ?s a ?subject_class }
            group by ?subject_class
            order by ?subject_class
        """
        self.describe_use_query = type_count_query("?s a <$class_long_IRI> . ?s <$prop_long_IRI> ?o", "o", fallback="'IRI'")

        self.prop_use_queries = {
            "count": """
            select (count(*) as ?triple_count) where { ?s <$prop_long_IRI> ?o }
            """,
            "domain": type_count_query("?s <$prop_long_IRI> ?o", "s"),
            "range": type_count_query("?s <$prop_long_IRI> ?o", "o")
        }

        self.prefix_query ="""
            PREFIX sh: <http://www.w3.org/ns/shacl#>
            PREFIX owl: <http://www.w3.org/2002/07/owl#>
            select ?pfx ?url where {
            ?onto a owl:Ontology .
            ?onto sh:declare ?declaration .
            ?declaration sh:prefix ?pfx; sh:namespace ?url.
            }
        """

    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def get_short_IRI(self, long_iri):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        for url in self.url2pfx:
            if long_iri.startswith(url):
                pfx = self.url2pfx[url]
                id = long_iri[len(url):]
                return ":".join([pfx, id ])
        return long_iri


    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def get_type_short_IRI(self, long_iri):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        # QLever reports the integers of the data as xsd:int
        short_iri = self.get_short_IRI(long_iri)
        return "xsd:integer" if short_iri == "xsd:int" else short_iri


    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def get_long_IRI(self, prefixed_iri):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        pfx, id = prefixed_iri.split(":")
        url = self.pfx2url[pfx]
        return "".join([url, id])

    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def load_prefixes(self):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        for pfx, url in self.prefix_rows():
            self.pfx2url[pfx] = url
            self.url2pfx[url] = pfx

    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    # The methods *_rows give the content of the data: here with queries,
    # in CountedModelBuilder from the counts made during the rdfication
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def prefix_rows(self):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        response = self.client.run_query(self.prefix_query)
        if not response.get("success"):
            log_it(f"ERROR while running query for getting prefixes", response.get("error_type"))
            log_it(response.get("error_msg"))
            sys.exit(2)
        return [(row["pfx"]["value"], row["url"]["value"]) for row in response.get("results").get("bindings")]

    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def load_use_for_prop_entities(self, entities):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        for entity_key in entities:
            entity = entities[entity_key]
            if entity["tag"] != "prop" : continue
            #print("entity_key:",entity_key)
            long_IRI = self.get_long_IRI(entity_key)
            for tag in self.prop_use_queries:
                for node_type, count in self.prop_use_rows(long_IRI, tag):
                    node_type = self.get_type_short_IRI(node_type) if tag != "count" else "xsd:integer"
                    if int(count) == 0: continue
                    if tag == "count": entities[entity_key]["count"] = int(count)
                    statement = " | ".join([entity_key, tag, node_type, count])
                    entities[entity_key]["usage"].append(statement)


    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def prop_use_rows(self, prop_IRI, tag):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        # (type of the node, number of triples)
        log_it("INFO", f"querying for usage of {prop_IRI}, {tag}")
        response = self.client.run_query(self.prop_use_queries[tag].replace("$prop_long_IRI", prop_IRI))
        if not response.get("success"):
            log_it(f"ERROR while running query for usage of entitites prop", response.get("error_type"))
            log_it(response.get("error_msg"))
            sys.exit(2)
        return [(row["node_type"]["value"] if tag != "count" else None, row["triple_count"]["value"])
                for row in response.get("results").get("bindings")]


    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def load_use_for_class_entities(self, entities):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        for entity_key in entities:
            entity = entities[entity_key]
            if entity["tag"] != "class" : continue
            long_IRI = self.get_long_IRI(entity_key)
            for prop_IRI, node_type, count in self.class_use_rows(long_IRI):
                subj = entity_key
                prop = self.get_short_IRI(prop_IRI)
                obj = self.get_type_short_IRI(node_type)
                if prop == "rdf:type" and subj == entity_key: entities[subj]["count"] = int(count)
                statement = " | ".join([subj, prop, obj, count])
                entities[subj]["usage"].append(statement)
                if obj in entities:
                    statement = " | ".join([subj, prop, obj, count])
                    entities[obj]["usage"].append(statement)


    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def class_use_rows(self, class_IRI):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        # (property, type of the objects, number of triples)
        log_it("INFO", f"querying for usage of {class_IRI}")
        for prop_row in self.run_class_use_query(self.class_prop_query.replace("$class_long_IRI", class_IRI)):
            prop_IRI = prop_row["property"]["value"]
            query = self.class_use_query.replace("$class_long_IRI", class_IRI).replace("$prop_long_IRI", prop_IRI)
            for row in self.run_class_use_query(query):
                yield prop_IRI, row["node_type"]["value"], row["triple_count"]["value"]


    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def run_class_use_query(self, query):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        response = self.client.run_query(query)
        if not response.get("success"):
            log_it(f"ERROR while running query for usage of entitites class", response.get("error_type"))
            log_it(response.get("error_msg"))
            sys.exit(2)
        return response.get("results").get("bindings")


    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def load_def_for_entities(self, query, tag, entities):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        relations = list()
        for subj, prop, obj in self.definition_rows(query, tag):
            subj, prop, obj = self.get_short_IRI(subj), self.get_short_IRI(prop), self.get_short_IRI(obj)
            relations.append( { "subj": subj, "prop": prop, "obj": obj } )
            if subj not in entities: entities[subj] = { "tag": tag , "count": 0, "definition": list(), "usage" : list() }
        for rel in relations:
            subj = rel["subj"]
            prop = rel["prop"]
            obj = rel["obj"]
            statement = " | ".join([subj, prop, obj])
            entities[subj]["definition"].append(statement)
            if obj in entities:
                statement = " | ".join([subj, prop, obj])
                entities[obj]["definition"].append(statement)


    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def definition_rows(self, query, tag):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        # the triples whose subject is a class (tag "class") or a property (tag "prop") of the ontology
        response = self.client.run_query(query)
        if not response.get("success"):
            log_it(f"ERROR while running query for definition of entities {tag}", response.get("error_type"))
            log_it(response.get("error_msg"))
            sys.exit(2)
        return [(row["subj"]["value"], row["prop"]["value"], row["obj"]["value"]) for row in response.get("results").get("bindings")]


    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def retrieve_and_save_model(self, jsonfile, note="", complete=True):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        entities = dict()

        self.load_prefixes()
        self.load_def_for_entities(self.class_def_query, "class", entities)
        self.load_def_for_entities(self.prop_def_query, "prop", entities)
        self.load_use_for_class_entities(entities)
        self.load_use_for_prop_entities(entities)

        data = dict()
        data["entities"] = entities
        data["pfx2url"] = self.pfx2url
        # says what the counts cover; complete is False while the rdfication isn't finished
        if note: data["counts_from"] = note
        data["complete"] = complete
        f_out = open(jsonfile, "w", encoding="utf-8")
        json.dump(data, f_out, indent=2, ensure_ascii=False)
        f_out.close()



    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    # Precomputes the answer of /describe/model, i.e. of
    #   select ?subject_class ?property ?object_type (count(*) as ?triple_count)
    #   where { ?s ?property ?o . ?s a ?subject_class . optional {?o a ?o_class}
    #           bind(coalesce(?o_class, datatype(?o), 'IRI') as ?object_type) }
    #   group by ?subject_class ?property ?object_type
    # which no store answers in reasonable time and memory on the whole data.
    # It's split into one query per class and property, as for the data model,
    # and saved as application/sparql-results+json.
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def retrieve_and_save_describe_model(self, jsonfile):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        t0 = datetime.datetime.now()
        bindings = self.describe_model_rows()
        bindings.sort(key=lambda b: (b["subject_class"]["value"], b["property"]["value"], b["object_type"]["value"]))
        data = {"head": {"vars": ["subject_class", "property", "object_type", "triple_count"]},
                "results": {"bindings": bindings}}
        with open(jsonfile, "w", encoding="utf-8") as f_out:
            json.dump(data, f_out, ensure_ascii=False)
        nb_classes = len({b["subject_class"]["value"] for b in bindings})
        log_it("INFO", f"saved {len(bindings)} /describe/model rows for {nb_classes} classes in {jsonfile}", duration_since=t0)


    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def describe_model_rows(self):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        bindings = list()
        classes = self.run_class_use_query(self.data_class_query)
        for class_row in classes:
            class_IRI = class_row["subject_class"]["value"]
            if class_row["subject_class"]["type"] != "uri": continue
            log_it("INFO", f"querying /describe/model counts for {class_IRI}")
            prop_rows = self.run_class_use_query(self.class_prop_query.replace("$class_long_IRI", class_IRI))
            for prop_row in prop_rows:
                prop_IRI = prop_row["property"]["value"]
                query = self.describe_use_query.replace("$class_long_IRI", class_IRI).replace("$prop_long_IRI", prop_IRI)
                for row in self.run_class_use_query(query):
                    bindings.append({
                        "subject_class": class_row["subject_class"],
                        "property": prop_row["property"],
                        "object_type": row["node_type"],
                        "triple_count": {"type": "literal", "datatype": "http://www.w3.org/2001/XMLSchema#integer",
                                         "value": row["triple_count"]["value"]}})
        return bindings


#-------------------------------------------------
class CountedModelBuilder(DataModelBuilder):
#-------------------------------------------------
    """The same files from the counts made during the rdfication (model_counts.py), without any query."""

    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def __init__(self, ns, model, ontology_file):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        # model: ModelCounts, with the counts of the ontology
        super().__init__(sparql_service="http://no-query")
        self.client = None
        self.ns = ns
        self.class_uses, self.property_uses = model.class_uses(), model.property_uses()
        self.definitions = list(Triples([ontology_file]))

    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def prefix_rows(self):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        return [(space.pfx, space.url) for space in self.ns.namespaces]

    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def definition_rows(self, query, tag):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        # same conditions as class_def_query and prop_def_query
        owl, rdfs = "http://www.w3.org/2002/07/owl#", "http://www.w3.org/2000/01/rdf-schema#"
        if tag == "class": kinds, not_in = {owl + "Class"}, (owl, "_:")
        else: kinds, not_in = {RDF_TYPE[:-4] + "Property"} | {owl + k + "Property" for k in ("Datatype", "Object", "Annotation", "Ontology")}, (owl, rdfs)
        subjects = {s for s, p, o in self.definitions if p == RDF_TYPE and o in kinds and not s.startswith(not_in)}
        # sorted without regard to case, as QLever does
        return sorted({(s, p, literal_value(o)) for s, p, o in self.definitions if s in subjects},
                      key=lambda t: [x.lower() for x in t] + list(t))

    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def prop_use_rows(self, prop_IRI, tag):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        count, domains, ranges = self.property_uses.get(prop_IRI) or (0, {}, {})
        if tag == "count": return [(None, str(count))]
        return self.typed(domains if tag == "domain" else ranges)

    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def class_use_rows(self, class_IRI):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        for prop_IRI, uses in sorted(self.class_uses.get(class_IRI, {}).items()):
            for node_type, count in self.typed(uses): yield prop_IRI, node_type, count

    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def typed(self, uses):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        # a node without a class is reported as an IRI, as in the queries
        return sorted((node_type or "http://www.w3.org/2001/XMLSchema#anyURI", str(n)) for node_type, n in uses.items())

    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def describe_model_rows(self):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        uri = lambda iri: {"type": "uri", "value": iri}
        return [{"subject_class": uri(cls), "property": uri(prop),
                 "object_type": uri(node_type) if node_type else {"type": "literal", "value": "IRI"},
                 "triple_count": {"type": "literal", "datatype": "http://www.w3.org/2001/XMLSchema#integer", "value": str(n)}}
                for cls, props in self.class_uses.items() for prop, uses in props.items() for node_type, n in uses.items()]


# - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
def literal_value(o):
# - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    # the value of an N-Triples literal, any other node as it is
    if o[0] != '"': return o
    special = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f"}
    def char(m):
        e = m.group(1)
        return chr(int(e[1:], 16)) if e[0] in "uU" else special.get(e, e)
    return re.sub(r"\\(u[0-9A-Fa-f]{4}|U[0-9A-Fa-f]{8}|.)", char, o[1:o.rfind('"')])



#-------------------------------------------------
if __name__ == '__main__':
#-------------------------------------------------
    optparser = OptionParser(usage="python datamodel_builder.py [--crlf] sparql_service_url output_file")
    optparser.add_option("-c", "--crlf",
        action="store_true", dest="with_crlf", default=False,
        help="When set, output file line sep is CR/LF instead of LF")
    (options, args) = optparser.parse_args()
    with_crlf = options.with_crlf
    if len(args) != 2:
        print("ERROR, usage is: python datamodel_builder.py [--crlf] sparql_service_url output_file")    
        sys.exit(1)

    builder = DataModelBuilder(sparql_service=args[0])
    builder.retrieve_and_save_model(jsonfile=args[1])

