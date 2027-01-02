"""Authenticated owner mapping controls; no business or worker execution routes."""
from fastapi import Depends, Query

from hive.enterprise.proposal_config import MappingPublish, MappingRevoke, ProposalMappingConfig

PREFIX = "/api/enterprise/proposal-mappings"


def install_proposal_routes(app,store,principal):
    service = ProposalMappingConfig(store)

    @app.post(PREFIX)
    def publish(body:MappingPublish,user=Depends(principal)):
        return service.publish(user,body)

    @app.get(PREFIX)
    def mappings(after_id:str|None=Query(default=None,max_length=160),limit:int=Query(default=100,ge=1,le=500),
                 family_id:str|None=Query(default=None,max_length=160),user=Depends(principal)):
        return service.list(user,after_id=after_id,limit=limit,family_id=family_id)

    @app.get(PREFIX+"/templates/{definition_id}/nodes/{node_id}")
    def template(definition_id:str,node_id:str,user=Depends(principal)):
        return service.template(user,definition_id,node_id)

    @app.get(PREFIX+"/{identifier}")
    def mapping(identifier:str,user=Depends(principal)):
        return service.get(user,identifier)

    @app.get(PREFIX+"/{identifier}/control")
    def control(identifier:str,user=Depends(principal)):
        return service.control(user,identifier)

    @app.post(PREFIX+"/{identifier}/revoke")
    def revoke(identifier:str,body:MappingRevoke,user=Depends(principal)):
        return service.revoke(user,identifier,body)

    return service
