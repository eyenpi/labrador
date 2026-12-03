"""The connectors, by the name a channel gives.

A connector is a module with four names:
  HOSTS   the short list of hosts it may ask, besides a channel's own host
  ROBOTS  whether its requests follow the site's robots rules
  KEY     the name of its key in the environment, or None
  poll    poll(poll: Poll) -> Result. It makes all its requests through poll.get.
"""

from labrador.fetch.connectors import github, huggingface, openalex, page, press, web, x

CONNECTORS = {"web": web, "page": page, "openalex": openalex, "github": github, "huggingface": huggingface, "x": x,
              "press": press}
