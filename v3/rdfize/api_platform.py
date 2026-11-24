
import os

# - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
class PlatformError(Exception): 
# - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    pass

# - - - - - - - - - - - - - - - - - - - - - - - - 
class ApiPlatform:
# - - - - - - - - - - - - - - - - - - - - - - - - 


    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def __init__(self, key):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 

        # the value of platform_key must be set from elsewhere:
        # - in main.py by reading ENV variable
        # - in cellapi_builder.py by a script argument
        # expected values are: local, test, prod
        if key.lower() not in ["local", "test", "prod"]: raise PlatformError(f"Invalid platform key: {key}")

        self.platform_key = key.lower()

        self.platform_dict = {
            # ---------------------------------
            # WARNING: no final "/", please !
            # ---------------------------------
            "local": {
                "base_IRI": "https://purl.expasy.org/sibils/rdf",                               # base URL for IRIs generated in sibils/c/t/o
                "help_IRI": "http://localhost:8891",                
                "public_sparql_IRI": "http://localhost/sparql",                                 # nginx, see ../nginx/nginx-rdf4sibils-qlever.conf
                "private_sparql_IRI" : "http://localhost:8891/sparql",
                "builder_sparql_IRI" : "http://localhost:8891/sparql"     
            },
            "test": {                
                "base_IRI": "https://purl.expasy.org/sibils/rdf",                               # base URL for IRIs generated in sibils/c/t/o
                "help_IRI": "http://rdfizer.lan.text-analytics.ch",                             # fastapi server URL (minus final / )
                "public_sparql_IRI": "http://rdfizer.lan.text-analytics.ch/sparql",
                "private_sparql_IRI" : "http://localhost:8891/sparql",
                "builder_sparql_IRI" : "http://localhost:8891/sparql"
            },
            "prod": {
                "base_IRI": "https://purl.expasy.org/sibils/rdf",                               # base URL for IRIs generated in sibils/c/t/o
                "help_IRI": "https://sparql.sibils.org",                                        # fastapi server URL (minus final / ) TODO: TO BE DEFINED
                "public_sparql_IRI": "https://sparql.sibils.org/sparql",
                "private_sparql_IRI" : "http://localhost:8891/sparql",
                "builder_sparql_IRI" : "http://localhost:8891/sparql"
            }
        }


    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def get_rdf_graph_IRI(self):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        # no final "/", please !
        # CAREFUL if you change this:
        # to be sync'ed with ./scripts/load_ttl_files.sh
        return "https://www.sibils.org/rdf/graphs/main"


    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def get_onto_preferred_prefix(self):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        # used as a descripor of the ontology in its ttl file
        return "sibils"


    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def get_rdf_base_IRI(self):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        # used as a base for all IRIs for cello, xref, 
        # org and cvcl namespaces  
        return self.platform_dict[self.platform_key]["base_IRI"]


    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def get_help_base_IRI(self):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        # used as a base for all IRIs for cello, xref 
        return self.platform_dict[self.platform_key]["help_IRI"]


    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def get_builder_sparql_service_IRI(self):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        # it is the URL of the sparql service used during ontology building
        # for determining term domains and ranges !!!
        # used on building sparql-editor related pages
        # with QLever the build uses its own server (build profile, long timeout),
        # see ../qlever/qlever_service.py
        if self.get_sparql_engine() == "qlever":
            port = os.getenv("SIBILS_QLEVER_BUILD_PORT", "7020")
            return os.getenv("SIBILS_BUILDER_SPARQL_URL", f"http://localhost:{port}")
        return self.platform_dict[self.platform_key]["builder_sparql_IRI"]


    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def get_public_sparql_service_IRI(self):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        # it is the public URL of the sparql service !!!
        # used on building sparql-editor related pages
        # SIBILS_PUBLIC_SPARQL_URL overrides it, e.g. to reach QLever directly when
        # there is no nginx in front of it (local development)
        return os.getenv("SIBILS_PUBLIC_SPARQL_URL", self.platform_dict[self.platform_key]["public_sparql_IRI"])


    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def get_private_sparql_service_IRI(self):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        # it is the private URL of the sparql service !!!
        # internal use for API only
        default = self.platform_dict[self.platform_key]["private_sparql_IRI"]
        if self.get_sparql_engine() == "qlever":
            # the public QLever server, reached directly and not through nginx
            default = f"http://localhost:{os.getenv('SIBILS_QLEVER_PORT', '7019')}"
        return os.getenv("SIBILS_PRIVATE_SPARQL_URL", default)


    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
    def get_sparql_engine(self):
    # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - 
        # qlever (default) or virtuoso
        return os.getenv("SIBILS_SPARQL_ENGINE", "qlever").lower()


