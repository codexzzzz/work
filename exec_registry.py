from typing import Dict
from exec_base import MarketAdapter
from exec_getgems import GetGemsAdapter
from exec_mrkt import MrktAdapter
from exec_native import NativeMarketAdapter
from exec_portals import PortalsAdapter

ADAPTERS: Dict[str, MarketAdapter] = {
    "getgems": GetGemsAdapter(),
    "portals": PortalsAdapter(),
    "mrkt": MrktAdapter(),
    "native": NativeMarketAdapter(),
}
