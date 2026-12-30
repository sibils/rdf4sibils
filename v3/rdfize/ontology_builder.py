import sys
from datetime import datetime
from namespace_term import Term
from namespace_registry import NamespaceRegistry
from ApiCommon import log_it, split_string
from api_platform import ApiPlatform
from sparql_client import EndpointClient
from tree_functions import Tree


#-------------------------------------------------
class OntologyBuilder:
#-------------------------------------------------

    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def __init__(self, platform: ApiPlatform, ns: NamespaceRegistry, describe_ranges_and_domains=True, model=None):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 

        # - - - - - - - - - - - - - - - - - - - - - - - - - - -         
        # load info from data_in used later by describe...() functions
        # - - - - - - - - - - - - - - - - - - - - - - - - - - -         
        self.platform = platform
        # counts made during the rdfication (model_counts.ModelCounts), None: queries on the build server
        self.property_uses = model.property_uses() if model else None
        self.ns = ns
        self.prefixes = list()
        for space in self.ns.namespaces: self.prefixes.append(space.getTtlPrefixDeclaration())
        lines = list()
        for space in self.ns.namespaces: lines.append(space.getSparqlPrefixDeclaration())
        rqPrefixes = "\n".join(lines)

        # - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        # store queries used to retrieve ranges and domains of properties from sparql endpoint
        # - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        self.client = EndpointClient(platform.get_builder_sparql_service_IRI(), self.ns)
        self.domain_query_template = rqPrefixes + """
            select ?prop ?value (count(distinct ?s) as ?count) where {
                values ?prop { $prop }
                ?s ?prop ?o .
                ?s rdf:type ?value .
            } group by ?prop ?value"""        
        self.range_query_template = rqPrefixes + """
            select  ?prop ?value (count(*) as ?count) where {
                values ?prop { $prop }
                ?s ?prop ?o .
                optional { ?o rdf:type ?cl . }
                BIND(
                IF (bound(?cl) , ?cl,  IF ( isIRI(?o), 'rdfs:Resource', datatype(?o))
                ) as ?value)
            } group by ?prop ?value"""


        self.setup_domains_ranges_to_remove()
        self.describe_terms()
        if describe_ranges_and_domains: self.describe_ranges_and_domains()


    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def setup_domains_ranges_to_remove(self):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        ns = self.ns

        self.rdfs_domain_to_remove = dict()
        # examples:
        #self.rdfs_domain_to_remove[ns.xxx.accession] = { ns.skos.Concept }
        #self.rdfs_domain_to_remove[ns.xxx.database] = { ns.skos.Concept  }

        self.rdfs_range_to_remove = dict()
        # examples:
        #self.rdfs_range_to_remove[ns.xxx.seeAlsoXref] = { ns.skos.Concept }
        #self.rdfs_range_to_remove[ns.xxx.isIdentifiedByXref] = { ns.skos.Concept }
        

    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def build_class_tree(self, local_only=False):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        ns = self.ns
        # NOW build tree with (local) child - parent relationships based on rdfs:subClassOf()
        edges = dict()
        relevant_namespaces = ns.namespaces
        #if local_only: relevant_namespaces = [ ns.some_namespace, ns.some_other, ... ]
        for space in relevant_namespaces:
            for term_id in space.terms:
                term: Term = space.terms[term_id]
                if not term.isA(ns.owl.Class): continue
                for parent_iri in term.props.get(ns.rdfs.subClassOf) or set():
                    if not local_only:
                        #print("DEBUG tree", term.iri, "has parent", parent_iri)
                        if term.iri in edges:
                            log_it(f"WARNING, multiple parents for {term.iri}:  parent {edges[term.iri]} replaced with {parent_iri}")
                        edges[term.iri] = parent_iri
        self.tree = Tree(edges)



    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def get_domains_and_ranges(self, term):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        # ({class of the subjects: count}, {class or datatype of the objects: count}) of a property
        # domains count triples, or distinct subjects when they come from the queries
        if self.property_uses is not None:
            pfx, name = term.iri.split(":", 1)
            url = next(space.url for space in self.ns.namespaces if space.pfx == pfx)
            _, domains, ranges = self.property_uses.get(url + name) or (0, {}, {})
            by_count = lambda uses: sorted(uses.items(), key=lambda x: (-x[1], x[0] or ""))
            return ({self.client.apply_prefixes(c): n for c, n in by_count(domains) if c},
                    {self.client.apply_prefixes(c) if c else "rdfs:Resource": n for c, n in by_count(ranges)})
        result = list()
        for what, template in [("domains", self.domain_query_template), ("ranges", self.range_query_template)]:
            log_it("DEBUG", "querying prop_name", term.iri, what)
            response = self.client.run_query(template.replace("$prop", term.iri))
            if not response.get("success"):
                log_it("ERROR", response.get("error_type"))
                log_it(response.get("error_msg"))
                sys.exit(2)
            result.append({self.client.apply_prefixes(row.get("value").get("value")): int(row.get("count").get("value"))
                           for row in response.get("results").get("bindings")})
        return tuple(result)


    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def describe_ranges_and_domains(self):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        self.build_class_tree()
        ns = self.ns
        for term_id in ns.sibilo.terms:
            term: Term = ns.sibilo.terms[term_id]
            if not term.isA(ns.rdf.Property): continue
            # gather domain classes
            domain_dic, range_dic = self.get_domains_and_ranges(term)

            # simplify domain
            domain_set1 = set(domain_dic.keys())
            if len(domain_set1)>3: 
                domain_set = self.tree.get_close_parent_set(domain_set1)
            else:
                domain_set = set(domain_set1)
            for domain_to_remove in self.rdfs_domain_to_remove.get(term.iri) or {}:
                domain_set = domain_set - { domain_to_remove }
            # DEBUG CODE
            # if domain_set1 != domain_set:
            #     print("domain simplified for", term_id)
            #     print("simplified :", domain_set)
            #     print("original   :", domain_set1)

            # ttl comment about domain classes found in data
            domain_comments = list()
            tmp = list()
            for k in domain_dic: tmp.append(f"{k}({domain_dic[k]})")
            for line in split_string(" ".join(tmp), 90):
                domain_comments.append("#   domain classes found in data: " + line)

            # simplify ranges
            range_set = set(range_dic.keys())
            if len(range_set)>3:
                range_set = self.tree.get_close_parent_set(range_set)
            # hack to replace xsd:date with rdfs:Literal to be OWL2 frienly                    
            if ns.xsd.dateDataType in range_set:
                range_set = range_set - { ns.xsd.dateDataType }
                range_set.add(ns.rdfs.Literal)
            for range_to_remove in self.rdfs_range_to_remove.get(term.iri) or {}:
                range_set = range_set - { range_to_remove } 
            # ttl comment about prop range
            range_comments = list()
            tmp = list()
            for k in range_dic: tmp.append(f"{k}({range_dic[k]})")
            for line in split_string(" ".join(tmp), 90):
                range_comments.append("#   range entities found in data: " + line)
            # check prop type
            prop_types = set() # we should have a single item in this set (otherwise OWL reasoners dislike it)
            for r in range_dic:
                if r.startswith("xsd:") or r == ns.rdfs.Literal: prop_types.add("owl:DatatypeProperty") 
                else: prop_types.add("owl:ObjectProperty") 
            if len(prop_types) == 0:
                # declared in the ontology but never used in the data, e.g. sibilo:more_specific_than_transitive
                log_it("INFO", term.iri, "not found in data, its type can't be checked")
            elif len(prop_types) != 1:
                log_it("ERROR", term.iri, "has not one and only one type", prop_types)
            else:
                declared_types = term.props.get(ns.rdf.type) # also includes rdf:Property
                found_type = prop_types.pop()
                if found_type not in declared_types and ns.owl.AnnotationProperty not in declared_types: 
                    log_it("ERROR", term.iri, f"range declaration {declared_types} does not match data {found_type}")
                        
            for domain in domain_set: ns.describe(term.iri, ns.rdfs.domain, domain)
            for comment in domain_comments: ns.describe(term.iri, "domain_comments", comment)
            for range in range_set: ns.describe(term.iri, ns.rdfs.range, range)
            for comment in range_comments: ns.describe(term.iri, "range_comments", comment)


    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def describe_terms(self):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        ns = self.ns

        #
        # Classes
        #

        # fabio:Expression subclasses
        ns.describe( ns.fabio.Book,                     ns.rdfs.subClassOf, ns.fabio.Expression)
        ns.describe( ns.fabio.Chapter,                     ns.rdfs.subClassOf, ns.fabio.Expression)
        ns.describe( ns.fabio.BookChapter,              ns.rdfs.subClassOf, ns.fabio.Chapter)
        ns.describe( ns.fabio.Thesis,                   ns.rdfs.subClassOf, ns.fabio.Book)
        ns.describe( ns.fabio.BachelorsThesis,          ns.rdfs.subClassOf, ns.fabio.Thesis)
        ns.describe( ns.fabio.MastersThesis,            ns.rdfs.subClassOf, ns.fabio.Thesis)
        ns.describe( ns.fabio.DoctoralThesis,           ns.rdfs.subClassOf, ns.fabio.Thesis)
        ns.describe( ns.fabio.Article,                  ns.rdfs.subClassOf, ns.fabio.Expression)
        ns.describe( ns.fabio.JournalArticle,           ns.rdfs.subClassOf, ns.fabio.Article)
        ns.describe( ns.fabio.SpecificationDocument,    ns.rdfs.subClassOf, ns.fabio.Expression)
        ns.describe( ns.fabio.PatentDocument,           ns.rdfs.subClassOf, ns.fabio.SpecificationDocument)
        ns.describe( ns.fabio.ReportDocument,           ns.rdfs.subClassOf, ns.fabio.Expression)
        ns.describe( ns.fabio.ProceedingsPaper,         ns.rdfs.subClassOf, ns.fabio.Expression)
        ns.describe( ns.fabio.ConferencePaper,          ns.rdfs.subClassOf, ns.fabio.ProceedingsPaper)
        ns.describe( ns.fabio.Letter,                   ns.rdfs.subClassOf, ns.fabio.Expression)
        ns.describe( ns.fabio.Abstract,                 ns.rdfs.subClassOf, ns.fabio.Expression)
        ns.describe( ns.fabio.Comment,                  ns.rdfs.subClassOf, ns.fabio.Expression)
        ns.describe( ns.fabio.NewsItem,                 ns.rdfs.subClassOf, ns.fabio.Expression)
        ns.describe( ns.fabio.Editorial,                ns.rdfs.subClassOf, ns.fabio.Expression)
        ns.describe( ns.fabio.ReviewArticle,            ns.rdfs.subClassOf, ns.fabio.Article)
        ns.describe( ns.fabio.BriefReport,              ns.rdfs.subClassOf, ns.fabio.ReportDocument)
        ns.describe( ns.fabio.Addendum,                 ns.rdfs.subClassOf, ns.fabio.Expression)
        ns.describe( ns.fabio.RapidCommunication,       ns.rdfs.subClassOf, ns.fabio.Expression)
        ns.describe( ns.fabio.LectureNotes,             ns.rdfs.subClassOf, ns.fabio.Expression)
    

        # sublasses of fabio:Work
        ns.describe( ns.fabio.Report,                   ns.rdfs.subClassOf, ns.fabio.Work)
        ns.describe( ns.fabio.CaseReport,               ns.rdfs.subClassOf, ns.fabio.Report)
        ns.describe( ns.fabio.TrialReport,              ns.rdfs.subClassOf, ns.fabio.Report)
        ns.describe( ns.fabio.ClinicalTrialReport,      ns.rdfs.subClassOf, ns.fabio.TrialReport)
        ns.describe( ns.fabio.Review,                   ns.rdfs.subClassOf, ns.fabio.Work)
        ns.describe( ns.fabio.SystematicReview,         ns.rdfs.subClassOf, ns.fabio.Review)
        ns.describe( ns.fabio.BookReview,               ns.rdfs.subClassOf, ns.fabio.Review)
        ns.describe( ns.fabio.ProductReview,            ns.rdfs.subClassOf, ns.fabio.Review)
        ns.describe( ns.fabio.Correction,               ns.rdfs.subClassOf, ns.fabio.Work)
        ns.describe( ns.fabio.Biography,                ns.rdfs.subClassOf, ns.fabio.Work)
        ns.describe( ns.fabio.TechnicalReport,          ns.rdfs.subClassOf, ns.fabio.Report)
        ns.describe( ns.fabio.MeetingReport,            ns.rdfs.subClassOf, ns.fabio.Report)
        ns.describe( ns.fabio.ScholarlyWork,            ns.rdfs.subClassOf, ns.fabio.Work)
        ns.describe( ns.fabio.MethodsPaper,             ns.rdfs.subClassOf, ns.fabio.ScholarlyWork)
        

        # Relationships with UniProt
        ns.describe( ns.fabio.BookChapter,              ns.skos.closeMatch, ns.up.Book_Citation)  # book citation is for book chapter !        
        ns.describe( ns.fabio.JournalArticle,           ns.skos.closeMatch, ns.up.Journal_Citation )
        ns.describe( ns.fabio.PatentDocument,           ns.skos.closeMatch, ns.up.Patent_Citation)
        ns.describe( ns.fabio.Thesis,                   ns.skos.closeMatch, ns.up.Thesis_Citation)
        ns.describe( ns.fabio.BachelorsThesis,          ns.skos.broadMatch, ns.up.Thesis_Citation)
        ns.describe( ns.fabio.MastersThesis,            ns.skos.broadMatch, ns.up.Thesis_Citation)
        ns.describe( ns.fabio.DoctoralThesis,           ns.skos.broadMatch, ns.up.Thesis_Citation)

        ns.describe( ns.sibilo.SibilsConceptScheme,     ns.rdfs.subClassOf, ns.skos.ConceptScheme)

        ns.describe( ns.sibilo.TableFooter, ns.rdfs.subClassOf, ns.deo.DiscourseElement)
        ns.describe( ns.deo.Caption, ns.rdfs.subClassOf, ns.deo.DiscourseElement)

        ns.describe( ns.doco.Abstract, ns.rdfs.subClassOf, ns.deo.DiscourseElement)
        ns.describe( ns.doco.Appendix, ns.rdfs.subClassOf, ns.deo.DiscourseElement)
        ns.describe( ns.doco.BackMatter, ns.rdfs.subClassOf, ns.deo.DiscourseElement)
        ns.describe( ns.doco.BodyMatter, ns.rdfs.subClassOf, ns.deo.DiscourseElement)
        ns.describe( ns.sibilo.FloatMatter, ns.rdfs.subClassOf, ns.deo.DiscourseElement)
        ns.describe( ns.doco.CaptionedBox, ns.rdfs.subClassOf, ns.deo.DiscourseElement)
        ns.describe( ns.doco.FrontMatter, ns.rdfs.subClassOf, ns.deo.DiscourseElement)
        ns.describe( ns.doco.Label, ns.rdfs.subClassOf, ns.deo.DiscourseElement)
        ns.describe( ns.doco.Glossary, ns.rdfs.subClassOf, ns.deo.DiscourseElement)               
        ns.describe( ns.doco.FigureBox, ns.rdfs.subClassOf, ns.deo.DiscourseElement)              
        ns.describe( ns.doco.BlockQuotation, ns.rdfs.subClassOf, ns.deo.DiscourseElement)         

        ns.describe( ns.doco.List, ns.rdfs.subClassOf, ns.deo.DiscourseElement)  
        ns.describe( ns.doco.ListOfReferences, ns.rdfs.subClassOf, ns.doco.List)     
        ns.describe( ns.doco.ListOfAgents,     ns.rdfs.subClassOf, ns.doco.List)       
        ns.describe( ns.doco.ListOfAuthors,       ns.rdfs.subClassOf, ns.doco.ListOfAgents)       
        ns.describe( ns.doco.ListOfOrganizations, ns.rdfs.subClassOf, ns.doco.ListOfAgents)       
        
        ns.describe( ns.doco.Paragraph, ns.rdfs.subClassOf, ns.deo.DiscourseElement)              
        ns.describe( ns.sibilo.ListItemBlock, ns.rdfs.subClassOf, ns.deo.DiscourseElement)          

        ns.describe( ns.doco.Section, ns.rdfs.subClassOf, ns.deo.DiscourseElement)
        ns.describe( ns.doco.SectionLabel, ns.rdfs.subClassOf, ns.deo.DiscourseElement)
        ns.describe( ns.doco.TextBox, ns.rdfs.subClassOf, ns.deo.DiscourseElement)
        ns.describe( ns.doco.Title, ns.rdfs.subClassOf, ns.deo.DiscourseElement)

        ns.describe( ns.doco.Table, ns.rdfs.subClassOf, ns.deo.DiscourseElement)                  
        ns.describe( ns.doco.TableBox, ns.rdfs.subClassOf, ns.deo.DiscourseElement)               

        ns.describe( ns.sibilo.WordSequence, ns.rdfs.subClassOf, ns.deo.DiscourseElement)
        ns.describe( ns.doco.Sentence, ns.rdfs.subClassOf, ns.sibilo.WordSequence)              
        ns.describe( ns.sibilo.TableCellValues, ns.rdfs.subClassOf, ns.sibilo.WordSequence)    
        ns.describe( ns.sibilo.TableColumnName, ns.rdfs.subClassOf, ns.sibilo.WordSequence)    

        ns.describe( ns.sibilo.MediaBlock, ns.rdfs.subClassOf, ns.deo.DiscourseElement)          
        ns.describe( ns.sibilo.ObjectIdBlock, ns.rdfs.subClassOf, ns.deo.DiscourseElement)       
        ns.describe( ns.sibilo.SpeechBlock, ns.rdfs.subClassOf, ns.deo.DiscourseElement)         
        ns.describe( ns.sibilo.StatementBlock, ns.rdfs.subClassOf, ns.deo.DiscourseElement)      
        ns.describe( ns.sibilo.VerseGroupBlock, ns.rdfs.subClassOf, ns.deo.DiscourseElement)     

        ns.describe( ns.sibilo.NexAnnotation, ns.rdfs.subClassOf, ns.oa.Annotation)
        ns.describe( ns.sibilo.AnnotationTarget, ns.rdfs.subClassOf, ns.oa.SpecificResource)
        
        

        #
        # Properties
        #
        ns.describe(ns.sibilo.more_specific_than, ns.rdfs.subPropertyOf, ns.skos.broader)
        ns.describe(ns.sibilo.more_specific_than_transitive, ns.rdfs.subPropertyOf, ns.skos.broaderTransitive)

        ns.describe(ns.schema.affiliation, ns.rdfs.subPropertyOf, ns.schema.memberOf)
        ns.describe(ns.schema.name, ns.owl.equivalentProperty, ns.dcterms.title)

        ns.describe(ns.fabio.hasNLMJournalTitleAbbreviation, ns.rdfs.subPropertyOf, ns.dcterms.identifier)
        ns.describe(ns.fabio.hasPubMedCentralId, ns.rdfs.subPropertyOf, ns.dcterms.identifier)
        ns.describe(ns.fabio.hasPubMedId, ns.rdfs.subPropertyOf, ns.dcterms.identifier)
        ns.describe( ns.prism.hasDOI, ns.rdfs.subPropertyOf, ns.dcterms.identifier)
        ns.describe( ns.prism.volume, ns.rdfs.subPropertyOf, ns.dcterms.identifier)
        ns.describe( ns.prism.issueIdentifier, ns.rdfs.subPropertyOf, ns.dcterms.identifier)

        ns.describe( ns.dcterms.creator, ns.rdfs.subPropertyOf, ns.dcterms.contributor)

        ns.describe( ns.sibilo.hasAnnotation, ns.owl.inverseOf, ns.IAO.is_about_0000136)

        ns.describe( ns.skos.altLabel, ns.rdfs.subPropertyOf, ns.rdfs.label)
        ns.describe( ns.skos.prefLabel, ns.rdfs.subPropertyOf, ns.rdfs.label)

        ns.describe( ns.sibilo.inCollection, ns.rdfs.subPropertyOf, ns.schema.category)
        ns.describe( ns.sibilo.seeAlsoAnnotated, ns.rdfs.subPropertyOf, ns.rdfs.seeAlso)


    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def get_onto_header(self, version="alpha"):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        ns = self.ns

        lines = list()

        # set last modification date for ontology
        now = datetime.now()
        date_string = now.strftime("%Y-%m-%d")
        
        # set ontology URL
        onto_url = "<" + self.get_onto_url() + ">"
        
        # set ontology abstract - appears in abstract onto page
        onto_abstract = open('md/onto_abstract.md', 'r').read()
        onto_abstract = onto_abstract.replace("$public_sparql_URL", ns.platform.get_public_sparql_service_IRI())

        # set ontology introduction - appears in onto page, section 1
        onto_intro = open('md/onto_intro.md', 'r').read()
        onto_intro = onto_intro.replace("$sibils_url", ns.sibils.url)
        onto_intro = onto_intro.replace("$sibilo_url", ns.sibilo.url)
        onto_intro = onto_intro.replace("$sibilt_url", ns.sibilt.url)
        onto_intro = onto_intro.replace("$sibilc_url", ns.sibilc.url)
        
        # set ontology description - appears in onto page, section 3 under webowl
        onto_descr = open('md/onto_descr.md', 'r').read()
        onto_descr = onto_descr.replace("$help_IRI", ns.platform.get_help_base_IRI())


        # Note: all the prefixes are declared in namespace.py but not necessarily all the properties because used only once...
        lines.append(onto_url)
        lines.append("    a " + ns.owl.Ontology + " ;")
        lines.append("    " + ns.rdfs.label + " " + ns.xsd.string("SIBiLS ontology") + " ;")
        lines.append("    " + ns.dcterms.created + " " + ns.xsd.date("2025-08-07") + " ;")
        lines.append("    " + ns.dcterms.modified + " " + ns.xsd.date(date_string) + " ;")
        lines.append("    " + ns.dcterms.description + " " + ns.xsd.string3(onto_descr) + " ;")
        lines.append("    " + ns.dcterms.license + " <http://creativecommons.org/licenses/by/4.0> ;")
        lines.append("    " + ns.dcterms.title + " " + ns.xsd.string("SIBiLS ontology") + " ;")

        version = " - ".join([version, str(datetime.now()), self.platform.platform_key])

        lines.append("    " + ns.dcterms.hasVersion + " " + ns.xsd.string(version) + " ;")
        lines.append("    " + ns.owl.versionInfo + " " + ns.xsd.string(version) + " ;")
        lines.append("    " + ns.dcterms.abstract + " " + ns.xsd.string3(onto_abstract) + " ;")
        lines.append("    " + ns.vann.preferredNamespacePrefix + " " + ns.xsd.string(self.platform.get_onto_preferred_prefix()) + " ;")
        #lines.append("    " + ns.bibo.status + " <http://purl.org/ontology/bibo/status/published> ;")
        lines.append("    " + ns.bibo.status + " <http://purl.org/ontology/bibo/status/draft> ;")
        lines.append("    " + ns.widoco.introduction + " " + ns.xsd.string3(onto_intro) + " ;")
        lines.append("    " + ns.rdfs.seeAlso + " " + ns.help.IRI("rdf-ontology") + " ;")   
        lines.append("    " + ns.widoco.rdfxmlSerialization + " " + ns.help.IRI("ontology.owl") + " ;")      
        lines.append("    " + ns.widoco.ntSerialization + " " + ns.help.IRI("ontology.nt") + " ;")      
        lines.append("    " + ns.widoco.turtleSerialization + " " + ns.help.IRI("ontology.ttl") + " ;")      
        lines.append("    " + ns.widoco.jsonldSerialization + " " + ns.help.IRI("ontology.jsonld") + " ;")
        lines.append("    " + ns.dcterms.contributor + " " + "<https://orcid.org/0000-0002-3374-2962>" + " ;") # patrick
        lines.append("    " + ns.dcterms.contributor + " " + "<https://orcid.org/0000-0003-2209-5218>" + " ;") # alex
        lines.append("    " + ns.dcterms.contributor + " " + "<https://orcid.org/0000-0002-7023-1045>" + " ;") # pam
        lines.append("    " + ns.dcterms.creator + " " + "<https://orcid.org/0000-0002-7023-1045>" + " ;")     # pam
        lines.append("    " + ns.dcterms.publisher + " " + "<https://www.sib.swiss>" + " ;")
        lines.append("    " + ns.dcterms.bibliographicCitation + " " + ns.xsd.string("(to be defined)") + " ;")
        

        # shacl declaration of prefixes for void tools        
        for elem in ns.namespaces:
            lines.append("    " + ns.sh.declare + " [ ")
            pfx = elem.pfx
            lines.append("        " + ns.sh._prefix  + " " + ns.xsd.string(pfx) + " ;")
            lines.append("        " + ns.sh.namespace  + " " + ns.xsd.string(elem.url) + " ;")
            lines.append("    ] ;")
        lines.append("    .")
        lines.append("")

        # lines.append("")
        # lines.append("<https://orcid.org/0000-0002-7023-1045>")
        # lines.append("    " + "<http://www.w3.org/ns/org#memberOf>" + " " + "<https://www.sib.swiss>" + " ;")
        # lines.append("    " + "<http://xmlns.com/foaf/0.1/name>" + " " + ns.xsd.string("Pierre-André Michel") + " ;")
        # lines.append("    .")

        lines.append("")
        return lines





    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def get_onto_url(self):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        onto_url = self.ns.sibilo.url
        if onto_url.endswith("#"): onto_url = onto_url[:-1]
        return onto_url

    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def get_onto_prefixes(self):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        return self.prefixes


    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def get_imported_terms(self):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        ns = self.ns
        lines = list()
        
        allButSibils = list(ns.namespaces)
        
        # remove basic ones
        allButSibils.remove(ns.xsd)
        allButSibils.remove(ns.rdf)
        allButSibils.remove(ns.rdfs)
        allButSibils.remove(ns.owl)
        allButSibils.remove(ns.sh)
        allButSibils.remove(ns.vann)
        allButSibils.remove(ns.bibo)
        allButSibils.remove(ns.widoco)
        
        # remove namespaces for our onto and data
        allButSibils.remove(ns.sibilo)
        allButSibils.remove(ns.sibils)
        allButSibils.remove(ns.sibilt)
        allButSibils.remove(ns.sibilc)
        
        # remove irrelevant ones
        allButSibils.remove(ns.help)

        for nspace in allButSibils: 
            log_it("INFO", "Ontology will describe terms from ", nspace.pfx, nspace.url)
            lines.extend(self.get_terms(nspace))
        return lines
    

    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def get_terms(self, nspace, owlType=None):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        lines = list()
        for id in nspace.terms:
            term: Term = nspace.terms[id]
            if owlType is None or term.isA(owlType):
                term_lines = self.ns.ttl_lines_for_ns_term(term)
                lines.extend(term_lines)
        return lines
    
    
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def get_onto_terms(self, owlType=None):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        return self.get_terms(self.ns.sibilo, owlType)
    

    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def get_onto_pretty_ttl_lines(self, version):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        ns = self.ns
        lines = list()    
        lines.append("\n#\n# Ontology properties\n#\n")
        lines.extend(self.get_onto_header(version))
        lines.append("#\n# External terms used in ontology\n#\n")
        lines.extend(self.get_imported_terms())
        lines.append("#\n# Classes defined in ontology\n#\n")
        lines.extend(self.get_onto_terms(ns.owl.Class))
        lines.append("#\n# Annotation Properties defined in ontology\n#\n")
        lines.extend(self.get_onto_terms(ns.owl.AnnotationProperty))
        lines.append("#\n# Object Properties defined in ontology\n#\n")
        lines.extend(self.get_onto_terms(ns.owl.ObjectProperty))
        lines.append("#\n# Datatype Properties defined in ontology\n#\n")
        lines.extend(self.get_onto_terms(ns.owl.DatatypeProperty))
        return lines


# =============================================
if __name__ == '__main__':
# =============================================
    platform = ApiPlatform("local")
    ns = NamespaceRegistry(platform)
    ob = OntologyBuilder(platform, ns)
    lines = ob.get_onto_pretty_ttl_lines("dev version")
    for l in lines: print(l)
