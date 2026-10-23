import os
"""
ParaView helpers for trame-llm.

Data movement policy
--------------------
All analysis that touches field data runs server-side via ProgrammableFilter.
Nothing large should move from pvserver to the Python client process.

Key functions:

    get_field_names(proxy) -> dict
        Returns field names and component counts from proxy metadata only
        (GetDataInformation). Zero data movement. Safe on any dataset size.

    run_server_script(proxy, script_path, params, output_type, name) -> proxy
        Reads a .py script file on the client, injects params as Python
        assignments, and embeds the result as a ProgrammableFilter.Script.
        The script executes on pvserver — no data crosses the connection.

    fetch_table(proxy) -> dict
        Fetches a small vtkTable from a ProgrammableFilter result.
        Only call on proxies whose output is intentionally small (KPIs,
        statistics, profiles). Never call on full field data.

    fetch_data(proxy) -> vtkDataObject
        RETAINED FOR CATALYST LIVE PATH ONLY. In Catalyst Live mode the
        simulation already reduces data in-situ before extraction, so
        fetching is safe. Do not call on full pvserver field data.

    ensure_flat_input(proxy) -> (flat_proxy, None, cleanup)
        Detects composite datasets using GetDataInformation() (no data
        movement) and creates a MergeBlocks filter if needed.
        Note: the second return value is always None (previously returned
        the fetched data object — callers should use get_field_names() or
        GetDataInformation() instead).
"""

import os
from contextlib import suppress

from paraview import servermanager, simple

PXM = servermanager.ProxyManager()


def is_remote():
    """True if connected to a separate pvserver process."""
    session = servermanager.ActiveConnection.Session
    return session.IsA("vtkSMSessionClient")


def fetch_data(proxy):
    """Get VTK data object from a proxy, works in-process or client-server.

    In-process (pvpython): returns the data directly via GetClientSideObject().
    Client-server (pvserver): uses servermanager.Fetch() to bring data to client.

    Always call simple.UpdatePipeline(proxy=proxy) before this if the pipeline
    may be stale.
    """
    simple.UpdatePipeline(proxy=proxy)
    if is_remote():
        return servermanager.Fetch(proxy)
    return proxy.GetClientSideObject().GetOutputDataObject(0)


def get_field_names(proxy) -> dict:
    """Return field names and bounds from proxy metadata.

    Uses GetDataInformation() — no data moves from pvserver to client.
    Safe on arbitrarily large datasets.

    Returns:
        {
          "point": {"FieldName": num_components, ...},
          "cell":  {"FieldName": num_components, ...},
          "bounds": [xmin, xmax, ymin, ymax, zmin, zmax],
        }
    """
    simple.UpdatePipeline(proxy=proxy)
    di = proxy.GetDataInformation()

    def _extract(array_info):
        result = {}
        for i in range(array_info.GetNumberOfArrays()):
            ai = array_info.GetArrayInformation(i)
            result[ai.GetName()] = ai.GetNumberOfComponents()
        return result

    return {
        "point": _extract(di.GetPointDataInformation()),
        "cell":  _extract(di.GetCellDataInformation()),
        "bounds": list(di.GetBounds()),
    }


def run_server_script(
    proxy,
    script_path: str,
    params: dict | None = None,
    output_type: str = "vtkTable",
    name: str = "ServerAnalysis",
) -> object:
    """Run a Python analysis script server-side via ProgrammableFilter.

    The script is read on the client and transmitted to pvserver as
    ProgrammableFilter.Script — no file access needed on pvserver.

    Parameters are injected at the top of the script as plain assignments:
        FIELD_NAME = "pressure"
        LOCATION   = "POINTS"

    The script receives inputs[0] and writes results to output.

    Args:
        proxy:       Input ParaView proxy.
        script_path: Absolute path to the .py script on the client.
        params:      Dict of names → values injected into the script.
        output_type: VTK output type string (default: "vtkTable").
        name:        Registration name for the resulting proxy.

    Returns:
        ProgrammableFilter proxy.
    """
    with open(script_path) as f:
        body = f.read()

    if params:
        injected = "\n".join(f"{k} = {v!r}" for k, v in params.items())
        script = f"# --- injected parameters ---\n{injected}\n# ---\n\n{body}"
    else:
        script = body

    pf = simple.ProgrammableFilter(Input=proxy, registrationName=name)
    pf.OutputDataSetType = output_type
    pf.Script = script
    simple.UpdatePipeline(proxy=pf)
    return pf


def fetch_table(proxy) -> dict:
    """Fetch a small vtkTable from a ProgrammableFilter result as a Python dict.

    ONLY call on proxies whose output is a small result table (KPIs,
    statistics, profiles). Never call on full field data.

    Single-row columns are unwrapped to a scalar value.
    """
    simple.UpdatePipeline(proxy=proxy)
    if is_remote():
        table = servermanager.Fetch(proxy)
    else:
        table = proxy.GetClientSideObject().GetOutputDataObject(0)

    result = {}
    for i in range(table.GetNumberOfColumns()):
        col = table.GetColumn(i)
        name = col.GetName()
        n = col.GetNumberOfValues()
        values = [col.GetValue(j) for j in range(n)]
        result[name] = values[0] if n == 1 else values

    # Also read field data scalars (used for mixed-length tables like boundary_layer)
    fd = table.GetFieldData()
    for i in range(fd.GetNumberOfArrays()):
        arr = fd.GetAbstractArray(i)
        name = arr.GetName()
        if name not in result:
            n = arr.GetNumberOfValues()
            values = [arr.GetVariantValue(j).ToDouble() for j in range(n)]
            result[name] = values[0] if n == 1 else values

    return result


def set_producer_output(producer, vtk_data):
    """Set output on a TrivialProducer, works in-process only.

    In pvserver mode GetClientSideObject() returns None — use
    create_table_source() or create_polyline_source() instead, which
    generate the data server-side via ProgrammableSource.
    """
    client_obj = producer.GetClientSideObject()
    if client_obj is None:
        raise RuntimeError(
            "set_producer_output: GetClientSideObject() returned None. "
            "In pvserver mode use create_table_source() or create_polyline_source() "
            "so data is generated server-side."
        )
    client_obj.SetOutput(vtk_data)
    simple.UpdatePipeline(proxy=producer)


def create_table_source(columns: dict, name: str = "Table") -> object:
    """Create a pipeline source containing a vtkTable, in-process or pvserver.

    Args:
        columns: Ordered dict of {column_name: [float, ...]} — all lists
                 must be the same length.  String columns are not supported
                 (field data / metadata should be added separately if needed).
        name:    Registration name for the proxy.

    Returns:
        ParaView proxy whose output is a vtkTable.
    """
    if is_remote():
        # ProgrammableSource executes on the server — embed column data in script
        col_repr = repr({k: list(v) for k, v in columns.items()})
        script = (
            "import vtk\n"
            f"columns = {col_repr}\n"
            "table = vtk.vtkTable()\n"
            "for col_name, values in columns.items():\n"
            "    arr = vtk.vtkFloatArray()\n"
            "    arr.SetName(col_name)\n"
            "    for v in values:\n"
            "        arr.InsertNextValue(float(v))\n"
            "    table.AddColumn(arr)\n"
            "output.ShallowCopy(table)\n"
        )
        src = simple.ProgrammableSource(registrationName=name)
        src.OutputDataSetType = "vtkTable"
        src.Script = script
        simple.UpdatePipeline(proxy=src)
        return src
    else:
        import vtk
        table = vtk.vtkTable()
        for col_name, values in columns.items():
            arr = vtk.vtkFloatArray()
            arr.SetName(col_name)
            for v in values:
                arr.InsertNextValue(float(v))
            table.AddColumn(arr)
        producer = simple.TrivialProducer(registrationName=name)
        producer.GetClientSideObject().SetOutput(table)
        simple.UpdatePipeline(proxy=producer)
        return producer


def create_polyline_source(points_3d, name="SampleLine"):
    """Create a pipeline source containing a polyline through given 3D points.

    Works in-process (TrivialProducer) or client-server (ProgrammableSource
    that generates the polyline on the server).

    Args:
        points_3d: Nx3 array-like of point coordinates.
        name: Registration name for the proxy.

    Returns:
        ParaView proxy whose output is a vtkPolyData with the polyline.
    """
    import numpy as np
    pts = np.asarray(points_3d)
    n = len(pts)

    if is_remote():
        # ProgrammableSource executes on server — no client→server data push
        pts_list = pts.tolist()
        script = (
            "import vtk\n"
            f"coords = {pts_list!r}\n"
            "pts = vtk.vtkPoints()\n"
            "for c in coords:\n"
            "    pts.InsertNextPoint(c[0], c[1], c[2])\n"
            "polyline = vtk.vtkPolyLine()\n"
            f"polyline.GetPointIds().SetNumberOfIds({n})\n"
            f"for i in range({n}):\n"
            "    polyline.GetPointIds().SetId(i, i)\n"
            "cells = vtk.vtkCellArray()\n"
            "cells.InsertNextCell(polyline)\n"
            "output.SetPoints(pts)\n"
            "output.SetLines(cells)\n"
        )
        prog = simple.ProgrammableSource(registrationName=name)
        prog.OutputDataSetType = "vtkPolyData"
        prog.Script = script
        simple.UpdatePipeline(proxy=prog)
        return prog
    else:
        # In-process: TrivialProducer is simpler and avoids script overhead
        import vtk
        vtk_points = vtk.vtkPoints()
        for pt in pts:
            vtk_points.InsertNextPoint(pt[0], pt[1], pt[2])
        polyline = vtk.vtkPolyLine()
        polyline.GetPointIds().SetNumberOfIds(n)
        for i in range(n):
            polyline.GetPointIds().SetId(i, i)
        cells = vtk.vtkCellArray()
        cells.InsertNextCell(polyline)
        polydata = vtk.vtkPolyData()
        polydata.SetPoints(vtk_points)
        polydata.SetLines(cells)
        producer = simple.TrivialProducer(registrationName=name)
        producer.GetClientSideObject().SetOutput(polydata)
        simple.UpdatePipeline(proxy=producer)
        return producer


def _get_pipeline_consumers(proxy):
    """
    Return list of pipeline source proxies that consume this proxy's output.
    
    Filters out internal consumers like representations and views,
    returning only named proxies in the "sources" group.
    """
    sm = proxy.SMProxy
    consumers = []
    for i in range(sm.GetNumberOfConsumers()):
        consumer_sm = sm.GetConsumerProxy(i)
        consumer_py = servermanager._getPyProxy(consumer_sm)
        if consumer_py is None or consumer_py is proxy:
            continue
        # Check if consumer is a pipeline source (not a representation/view)
        group = consumer_sm.GetXMLGroup()
        if group in ("sources", "filters"):
            consumers.append(consumer_py)
    return consumers


def safe_delete(proxy, force=False):
    """
    Delete a ParaView proxy with consumer safety check.
    
    Use this instead of simple.Delete() to prevent breaking the pipeline
    by deleting proxies that have downstream dependents.
    
    Args:
        proxy: ParaView proxy to delete.
        force: If True, delete even if consumers exist.
    
    Returns:
        True if deleted, False if skipped (has consumers and force=False).
    """
    if proxy is None:
        return True
    
    consumers = _get_pipeline_consumers(proxy)
    if consumers and not force:
        names = []
        for c in consumers:
            pxm = servermanager.ProxyManager()
            name = pxm.GetProxyName(c.GetXMLGroup(), c) or str(c)
            names.append(name)
        print(
            f"[safe_delete] Skipping: {len(consumers)} downstream consumer(s): {names}. "
            f"Delete those first or use force=True."
        )
        return False
    
    simple.Delete(proxy)
    return True


# Python name → XML name mapping for common filters.
# ParaView's simple module uses Python names, but the proxy manager
# registers them under XML names.
FILTER_NAME_MAP = {
    'Slice': 'Cut',
    'Clip': 'Clip',
    'Contour': 'Contour',
    'StreamTracer': 'StreamTracer',
    'Glyph': 'Glyph',
    'Calculator': 'Calculator',
    'Gradient': 'Gradient',
    'Threshold': 'Threshold',
    'ExtractSurface': 'DataSetSurfaceFilter',
    'IntegrateVariables': 'IntegrateAttributes',
    'PlotOverLine': 'ProbeLine',
    'CellDatatoPointData': 'CellDataToPointData',
    'PointDatatoCellData': 'PointDataToCellData',
    'Transform': 'Transform',
    'Warp': 'WarpByScalar',
    'WarpByVector': 'WarpVector',
    'MergeBlocks': 'MergeBlocks',
    'ExtractBlock': 'ExtractBlock',
    'ResampleWithDataset': 'ResampleWithDataset',
}

# Reverse lookup: XML name → Python name
_XML_TO_PYTHON = {v: k for k, v in FILTER_NAME_MAP.items()}

# Infrastructure filters: same type + same input = always reuse.
# These are pipeline plumbing, never user-facing visualizations.
INFRASTRUCTURE_FILTERS = frozenset({
    'MergeBlocks',
    'ExtractSurface',
    'CellDatatoPointData',
    'PointDatatoCellData',
})


def find_existing_filter(filter_type, input_proxy):
    """
    Find an existing pipeline filter matching type and input.
    
    Searches the current pipeline for a filter whose XML type matches
    filter_type and whose Input property points to input_proxy.
    
    Args:
        filter_type: Python name (e.g., 'MergeBlocks') or XML name (e.g., 'Cut').
        input_proxy: ParaView proxy that should be the filter's input.
    
    Returns:
        Matching proxy if found, None otherwise.
    """
    # Resolve to XML name
    xml_name = FILTER_NAME_MAP.get(filter_type, filter_type)
    
    for _, proxy in simple.GetSources().items():
        if proxy.SMProxy.GetXMLName() != xml_name:
            continue
        
        # Check input matches — compare SMProxy identity, not Python wrappers
        try:
            inp = proxy.Input
            if hasattr(inp, "GetData"):
                inp = inp.GetData()
            if inp is not None and inp.SMProxy is input_proxy.SMProxy:
                return proxy
        except (AttributeError, TypeError):
            continue
    
    return None


def ensure_flat_input(proxy):
    """
    Resolve a proxy to a single (non-composite) dataset.
    
    If the proxy output is already a flat dataset (vtkUnstructuredGrid,
    vtkPolyData, etc.), returns it directly. If the output is composite
    (vtkMultiBlockDataSet, vtkPartitionedDataSet, etc.), finds or creates
    a MergeBlocks filter to flatten it.
    
    Returns:
        (flat_proxy, data, cleanup) where:
            flat_proxy: proxy whose output is a single dataset
                        (original proxy or a MergeBlocks)
            data:       vtkDataObject from flat_proxy's output
            cleanup:    proxy to safe_delete when done, or None if
                        flat_proxy is the original or a reused filter
    """
    simple.UpdatePipeline(proxy=proxy)
    di = proxy.GetDataInformation()
    dataset_type = di.GetDataSetTypeAsString()

    composite_types = (
        "vtkMultiBlockDataSet",
        "vtkPartitionedDataSet",
        "vtkPartitionedDataSetCollection",
    )

    if not any(dataset_type == t for t in composite_types):
        # Already flat — return proxy directly, no data movement
        return proxy, None, None

    # Composite data — find or create MergeBlocks
    existing = find_existing_filter("MergeBlocks", proxy)
    if existing is not None:
        simple.UpdatePipeline(proxy=existing)
        return existing, None, None  # No cleanup — it's shared

    # Create new MergeBlocks
    merge = simple.MergeBlocks(Input=proxy)
    simple.UpdatePipeline(proxy=merge)
    return merge, None, merge  # Caller owns cleanup


from contextlib import contextmanager

@contextmanager
def shared_merge(proxy):
    """
    Context manager that ensures a MergeBlocks exists for a composite proxy
    for the duration of the block.  All ensure_flat_input() calls inside the
    block will find and reuse it (cleanup=None), avoiding repeated
    create/destroy cycles.
    
    For non-composite data, this is a no-op.
    
    Usage:
        with shared_merge(reader_proxy):
            stats = field_statistics(proxy)       # reuses MergeBlocks
            streamwise = detect_streamwise(proxy)  # reuses MergeBlocks
            wake = detect_wake(proxy)              # reuses MergeBlocks
        # MergeBlocks cleaned up here
    """
    flat_proxy, data, cleanup = ensure_flat_input(proxy)
    try:
        yield flat_proxy, data
    finally:
        if cleanup:
            safe_delete(cleanup, force=True)


class ParaViewMCP:
    def __init__(self, app):
        self.app = app

    def render(self):
        self.app.update()

    def update_active(self, proxy=None):
        simple.SetActiveSource(proxy)
        if self.app.ctrl.on_active_proxy_change.exists():
            self.app.ctrl.on_active_proxy_change()

    def pipeline_changed(self):
        if self.app.ctrl.on_data_change.exists():
            self.app.ctrl.on_data_change()
        # Force state push to client
        if hasattr(self.app, 'update'):
            self.app.update()

    def update_visibility(self):
        if self.app.ctrl.on_data_change.exists():
            self.app.ctrl.on_data_change()

    def get_proxy_name(self, proxy):
        # First try GetSources - most reliable
        for name, p in simple.GetSources().items():
            if p == proxy:
                return name[0]
        # Fallback to PXM
        group = proxy.GetXMLGroup()
        return PXM.GetProxyName(group, proxy)

    def get_proxy_from_name(self, name=None):
        proxy = self.active_source
        if name is None:
            return proxy
        name = self.match_name(name, self.list_existing_proxies())
        if name is not None:
            proxy = simple.FindSource(name) or proxy

        return proxy

    @property
    def active_view(self):
        return simple.GetActiveView()

    @property
    def active_source(self):
        return simple.GetActiveSource()

    @property
    def active_representation(self):
        proxy = self.active_source
        if proxy is None:
            return None

        return simple.GetRepresentation(proxy, view=self.active_view)

    # Common CFD field name aliases for semantic resolution
    FIELD_ALIASES = {
        # Pressure aliases
        "pressure": ["p", "P", "press", "static_pressure", "Pressure"],
        # Velocity aliases  
        "velocity": ["U", "Velocity", "velocity", "u_vec", "vel"],
        # Density aliases
        "density": ["rho", "Density", "ρ"],
        # Temperature aliases
        "temperature": ["T", "temp", "Temperature"],
        # Derived fields
        "q_criterion": ["Q", "QCriterion", "qcriterion", "q-criterion"],
        "vorticity": ["Vorticity", "omega", "ω", "curl_U"],
    }

    def match_name(self, name, values):
        """Match a field name against available values, with semantic aliasing."""
        matching = {}
        for n in values:
            matching[n.replace(" ", "").lower()] = n

        safe_name = name.replace(" ", "").lower()
        
        # Try direct match first
        if safe_name in matching:
            return matching[safe_name]
        
        # Try semantic aliasing
        for canonical, aliases in self.FIELD_ALIASES.items():
            if safe_name == canonical or name in aliases:
                # Found a semantic match, look for any alias in available values
                for alias in aliases:
                    alias_key = alias.replace(" ", "").lower()
                    if alias_key in matching:
                        return matching[alias_key]
        
        return None

    def get_representation(self, proxy):
        return simple.GetRepresentation(proxy, view=self.active_view)

    @property
    def mcp(self):
        return {
            "name": "ParaView LLM Controller",
            "instructions": """
                This server provides control into a ParaView visualization application
                so you can control and query the data processing and visualization.
            """,
            "tools": [
                self.create,
                self.list_properties,
                self.list_compatible_filters,
                self.proxy_info,
                self.delete_proxy,
                self.find_or_create,
                self.update_integer_property,
                self.update_float_property,
                self.update_list_property,
                self.update_string_property,
                self.update_sub_property,
                self.activate_proxy,
                self.reset_camera,
                self.focus_on,
                self.update_color,
                self.update_representation,
                self.rename,
                self.show_or_hide,
            ],
            "resources": {
                # Only small resources - sources/filters are too large (200KB+)
                "resource://proxies": self.list_existing_proxies,
                "resource://fields": self.available_fields,
            },
        }

    def list_available_sources(self) -> dict:
        """
        Provides the list of sources available to ParaView
        for loading and injecting data to your visualization.

        This will return a dictionary where the key is the name of the source and the value is its description.
        This is useful to identify which source you might be looking for in order to load your data.
        """
        result = {}
        for key in dir(servermanager.sources):
            result[key] = getattr(servermanager.sources, key).__doc__

        return result

    def list_available_filters(self) -> dict:
        """
        Provides the list of filters available inside ParaView
        to process or analyse your data.

        This will return a dictionary where the key is the name of the filter and the value its description.
        This is useful to identify which filter you are looking for in order to perform a given operation on your data.
        """
        result = {}
        for key in dir(servermanager.filters):
            result[key] = getattr(servermanager.filters, key).__doc__

        return result

    def list_compatible_filters(self, proxy_name: str | None = None) -> dict:
        """
        List filters that can accept the specified proxy (or active proxy) as input.
        
        This checks ParaView's input domain validation to determine compatibility.
        
        Args:
            proxy_name: Name of proxy to check. If None, uses active source.
        
        Returns:
            dict with 'compatible' (list of filter names that accept this input)
        """
        proxy = self.get_proxy_from_name(proxy_name)
        if proxy is None:
            return {"error": "No proxy specified or active"}
        
        # Use the module-level name map
        pxm = servermanager.ProxyManager()
        compatible = []
        
        for py_name, xml_name in FILTER_NAME_MAP.items():
            proto = pxm.GetPrototypeProxy('filters', xml_name)
            if not proto:
                continue
            inp = proto.GetProperty('Input')
            if not inp:
                continue
            try:
                inp.SetInputConnection(0, proxy.SMProxy, 0)
                if inp.IsInDomains() == 1:
                    compatible.append(py_name)
            except:
                pass
        
        return {
            "proxy": self.get_proxy_name(proxy),
            "compatible_filters": compatible,
        }

    def proxy_info(self, proxy_name: str | None = None) -> dict:
        """
        Get detailed pipeline information about a proxy.
        
        Returns consumer count (downstream dependents), input connections,
        whether the proxy can be safely deleted, and compatible filters.
        
        Use this to understand the pipeline DAG before modifying or deleting proxies.
        
        Args:
            proxy_name: Name of proxy to inspect. If None, uses active source.
        
        Returns:
            dict with:
                - name: proxy display name
                - xml_type: ParaView XML type name (e.g., 'Cut', 'StreamTracer')
                - num_consumers: number of downstream proxies that use this as input
                - consumers: list of consumer proxy names
                - input_name: name of the input proxy (None for sources/readers)
                - is_leaf: True if no downstream consumers (safe to delete)
                - can_delete: True if proxy can be safely removed without breaking pipeline
                - is_reader: True if this is a data source/reader
        """
        proxy = self.get_proxy_from_name(proxy_name)
        if proxy is None:
            return {"error": "No proxy specified or active"}
        
        name = self.get_proxy_name(proxy)
        
        # Consumer info via shared utility
        pipeline_consumers = _get_pipeline_consumers(proxy)
        consumers = []
        for c in pipeline_consumers:
            cname = self.get_proxy_name(c)
            if cname and cname != name:
                consumers.append(cname)
        # Deduplicate (a proxy can appear multiple times via different ports)
        consumers = list(dict.fromkeys(consumers))
        
        # Input info
        input_proxy = None
        with suppress(AttributeError):
            inp = proxy.Input
            if inp is not None:
                if hasattr(inp, "GetData"):
                    inp = inp.GetData()
                if hasattr(inp, "IsA"):
                    input_proxy = self.get_proxy_name(inp)
        
        # Reader detection
        xml_type = proxy.SMProxy.GetXMLName()
        is_reader = "Reader" in xml_type or "Source" in xml_type
        
        # A proxy can be deleted if it has no consumers (leaf node) and is not a reader
        is_leaf = len(consumers) == 0
        can_delete = is_leaf and not is_reader
        
        return {
            "name": name,
            "xml_type": xml_type,
            "num_consumers": len(consumers),
            "consumers": consumers,
            "input_name": input_proxy,
            "is_leaf": is_leaf,
            "can_delete": can_delete,
            "is_reader": is_reader,
        }

    def delete_proxy(self, proxy_name: str, force: bool = False) -> dict:
        """
        Safely delete a proxy from the pipeline.
        
        Checks for downstream consumers before deletion. If the proxy has
        consumers (other filters depend on it), deletion is refused unless
        force=True.
        
        Args:
            proxy_name: Name of the proxy to delete.
            force: If True, delete even if consumers exist (may break pipeline).
        
        Returns:
            dict with 'status', 'deleted_name', or 'error'
        """
        proxy = self.get_proxy_from_name(proxy_name)
        if proxy is None:
            return {"error": f"Proxy '{proxy_name}' not found"}
        
        name = self.get_proxy_name(proxy)
        info = self.proxy_info(proxy_name)
        
        if "error" in info:
            return info
        
        if info["is_reader"]:
            return {
                "error": f"'{name}' is a data source/reader and cannot be deleted",
                "xml_type": info["xml_type"],
            }
        
        if not info["is_leaf"] and not force:
            return {
                "error": f"'{name}' has {info['num_consumers']} downstream consumer(s): {info['consumers']}. "
                         f"Delete those first, or use force=True.",
                "consumers": info["consumers"],
            }
        
        try:
            deleted = safe_delete(proxy, force=force)
            if not deleted:
                return {"error": f"'{name}' still has downstream consumers — delete those first."}
            self.pipeline_changed()
            return {
                "status": "deleted",
                "deleted_name": name,
                "forced": force and not info["is_leaf"],
            }
        except Exception as e:
            return {"error": f"Delete failed: {e}"}

    def find_or_create(
        self,
        filter_type: str,
        input_proxy: str | None = None,
        reuse: bool = True,
    ) -> dict:
        """
        Find an existing filter or create a new one.
        
        For infrastructure filters (MergeBlocks, ExtractSurface, CellDatatoPointData),
        reuse is automatic when a matching type+input exists in the pipeline.
        For visualization filters (Slice, Contour, StreamTracer), a new proxy is
        created by default unless reuse=True is explicitly set.
        
        Args:
            filter_type: Python name of the filter (e.g., "MergeBlocks", "Slice")
            input_proxy: Name of input proxy. If None, uses active source.
            reuse: If True, return existing matching filter instead of creating new.
                   Defaults to True. Infrastructure filters always reuse regardless.
        
        Returns:
            dict with 'name', 'type', 'reused' (bool), or 'error'
        """
        # Resolve input
        input_obj = self.get_proxy_from_name(input_proxy)
        if input_obj is None:
            return {"error": f"Could not find input proxy '{input_proxy}'"}
        
        # Infrastructure filters always reuse
        should_reuse = reuse or (filter_type in INFRASTRUCTURE_FILTERS)
        
        if should_reuse:
            existing = find_existing_filter(filter_type, input_obj)
            if existing is not None:
                simple.UpdatePipeline(proxy=existing)
                return {
                    "name": self.get_proxy_name(existing),
                    "type": filter_type,
                    "reused": True,
                }
        
        # Create new
        filters = self.list_available_filters()
        name = self.match_name(filter_type, list(filters.keys()))
        if name is None:
            return {"error": f"Unknown filter type '{filter_type}'"}
        
        proxy = getattr(simple, name)(Input=input_obj)
        simple.UpdatePipeline(proxy=proxy)
        
        created_name = self.get_proxy_name(proxy)
        return {
            "name": created_name,
            "type": name,
            "reused": False,
        }

    def create(self, proxy_name: str, input_proxy: str = None, hide_others: bool = True) -> dict:
        """
        Add or create a new source or filter into ParaView using one of the available sources or filters.
        
        Args:
            proxy_name: Name of the source or filter to create (e.g., "StreamTracer", "Slice")
            input_proxy: Optional name of proxy to use as Input. If not specified, uses active source.
            hide_others: If True, hide all other proxies when creating the filter (default: True)
        
        Returns:
            dict with 'name' (created proxy name), 'type' (filter/source type), or 'error'
        """
        sources = self.list_available_sources()
        filters = self.list_available_filters()

        # Resolve input proxy if specified
        input_obj = None
        if input_proxy:
            input_obj = self.get_proxy_from_name(input_proxy)
            if input_obj is None:
                return {"error": f"Could not find input proxy '{input_proxy}'"}

        name = self.match_name(proxy_name, list(sources.keys()))
        if name:
            proxy = getattr(simple, name)()
            self.pipeline_changed()
            simple.Show()
            self.reset_camera()
            created_name = self.get_proxy_name(proxy)
            return {"name": created_name, "type": name, "source": "sources"}

        name = self.match_name(proxy_name, list(filters.keys()))
        if name in filters:
            # Auto-reuse infrastructure filters (MergeBlocks, ExtractSurface, etc.)
            actual_input = input_obj if input_obj else self.active_source
            if name in INFRASTRUCTURE_FILTERS and actual_input is not None:
                existing = find_existing_filter(name, actual_input)
                if existing is not None:
                    simple.UpdatePipeline(proxy=existing)
                    created_name = self.get_proxy_name(existing)
                    return {"name": created_name, "type": name, "source": "filters", "reused": True}
            
            if input_obj:
                proxy = getattr(simple, name)(Input=input_obj)
            else:
                proxy = getattr(simple, name)()
            
            # Hide other proxies if requested
            if hide_others:
                for pname, p in simple.GetSources().items():
                    if p != proxy:
                        try:
                            simple.Hide(p, self.active_view)
                        except:
                            pass
            
            self.pipeline_changed()
            simple.Show()
            self.reset_camera()
            created_name = self.get_proxy_name(proxy)
            return {"name": created_name, "type": name, "source": "filters"}

        return {"error": f"The proxy {proxy_name} is not something that can be added or created inside ParaView."}

    def list_properties(self, proxy_name: str | None) -> dict | str:
        """
        Return the list of property names available for the activated filter or source along with its current value.
        """
        proxy = self.get_proxy_from_name(proxy_name)
        if proxy is None:
            return "Please select a source or filter first."

        result = {}
        for n in proxy.ListProperties():
            with suppress(AttributeError):
                v = getattr(proxy, n)
                if hasattr(v, "GetData"):
                    v = v.GetData()

                if hasattr(v, "IsA"):
                    name = self.get_proxy_name(v)
                    v = v.GetXMLLabel() if name is None else name

                result[n] = v

        return result

    def update_integer_property(
        self, property_name: str, property_value: int, proxy_name: str | None = None
    ) -> dict:
        """
        Update an integer based property using its given name and value using the currently active proxy.
        If the proxy name is not provided, the active proxy will be used.
        
        Returns:
            dict with 'name' (proxy name), 'property', 'value', or 'error'
        """
        proxy = self.get_proxy_from_name(proxy_name)
        if proxy is None:
            return {"error": "Please select a source or filter first."}

        name = self.match_name(property_name, proxy.ListProperties())
        if name is None:
            return {"error": f"Could not find {property_name} inside available properties {proxy.ListProperties()}"}

        try:
            setattr(proxy, name, property_value)
            self.render()
            return {"name": self.get_proxy_name(proxy), "property": name, "value": property_value}
        except Exception as e:
            return {"error": str(e)}

    def update_float_property(
        self, property_name: str, property_value: float, proxy_name: str | None = None
    ) -> dict:
        """
        Update a floating point based property using its given name and value using the currently active proxy.
        If the proxy name is not provided, the active proxy will be used.
        
        Returns:
            dict with 'name' (proxy name), 'property', 'value', or 'error'
        """
        proxy = self.get_proxy_from_name(proxy_name)
        if proxy is None:
            return {"error": "Please select a source or filter first."}

        name = self.match_name(property_name, proxy.ListProperties())
        if name is None:
            return {"error": f"Could not find {property_name} inside available properties {proxy.ListProperties()}"}

        try:
            setattr(proxy, name, property_value)
            self.render()
            return {"name": self.get_proxy_name(proxy), "property": name, "value": property_value}
        except Exception as e:
            return {"error": str(e)}

    def update_list_property(
        self,
        property_name: str,
        property_value: list[float],
        proxy_name: str | None = None,
    ) -> dict:
        """
        Set an array property, such as contour values, to a complete list of values.
        If the proxy name is not provided, the active proxy will be used.

        Each call replaces the whole list. To set several values, pass all of them
        in one call (for example Isosurfaces = [5, 10, 20]); separate calls with one
        value each leave only the last value.

        Returns:
            dict with 'name' (proxy name), 'property', 'value', or 'error'
        """
        proxy = self.get_proxy_from_name(proxy_name)
        if proxy is None:
            return {"error": "Please select a source or filter first."}

        name = self.match_name(property_name, proxy.ListProperties())
        if name is None:
            return {"error": f"Could not find {property_name} inside available properties {proxy.ListProperties()}"}

        try:
            setattr(proxy, name, property_value)
            self.render()
            return {"name": self.get_proxy_name(proxy), "property": name, "value": property_value}
        except Exception as e:
            return {"error": str(e)}

    def update_string_property(
        self, property_name: str, property_value: str, proxy_name: str | None = None
    ) -> dict:
        """
        Update a string or enumeration property using its given name and value.
        Use this for properties like SeedType, IntegrationDirection, etc.
        If the proxy name is not provided, the active proxy will be used.
        
        Returns:
            dict with 'name' (proxy name), 'property', 'value', or 'error'
        """
        proxy = self.get_proxy_from_name(proxy_name)
        if proxy is None:
            return {"error": "Please select a source or filter first."}

        name = self.match_name(property_name, proxy.ListProperties())
        if name is None:
            return {"error": f"Could not find {property_name} inside available properties {proxy.ListProperties()}"}

        try:
            setattr(proxy, name, property_value)
            self.render()
            return {"name": self.get_proxy_name(proxy), "property": name, "value": property_value}
        except Exception as e:
            return {"error": str(e)}

    def update_sub_property(
        self,
        property_name: str,
        sub_property_name: str,
        sub_property_value: list[float] | float | int | str,
        proxy_name: str | None = None,
    ) -> dict:
        """
        Update a sub-property of a property object.
        
        Some ParaView properties are objects with their own sub-properties.
        For example, StreamTracer has a SeedType property which is an object
        with Center, Radius, and NumberOfPoints sub-properties.
        
        Use this to set properties like:
        - SeedType.Center = [0.5, 0.9, 0.0]
        - SeedType.Radius = 0.3
        - SeedType.NumberOfPoints = 15
        - SliceType.Origin = [0, 0, 0]
        - SliceType.Normal = [1, 0, 0]
        
        Args:
            property_name: The parent property name (e.g., "SeedType", "SliceType")
            sub_property_name: The sub-property name (e.g., "Center", "Radius")
            sub_property_value: The value to set
            proxy_name: Optional proxy name, uses active if not provided
        
        Returns:
            dict with 'name' (proxy name), 'property', 'sub_property', 'value', or 'error'
        """
        proxy = self.get_proxy_from_name(proxy_name)
        if proxy is None:
            return {"error": "Please select a source or filter first."}

        name = self.match_name(property_name, proxy.ListProperties())
        if name is None:
            return {"error": f"Could not find {property_name} inside available properties {proxy.ListProperties()}"}

        try:
            parent_prop = getattr(proxy, name)
            
            # Check if sub-property exists and provide helpful feedback if not
            if not hasattr(parent_prop, sub_property_name):
                # Get current type/value of parent property for context
                current_type = type(parent_prop).__name__
                available_attrs = [a for a in dir(parent_prop) if not a.startswith('_') and not callable(getattr(parent_prop, a, None))]
                
                # For SeedType specifically, give actionable advice
                if name == "SeedType":
                    current_seed = str(parent_prop)
                    return {"error": (f"Sub-property '{sub_property_name}' not available on SeedType. "
                            f"Current SeedType is '{current_seed}'. "
                            f"To use {sub_property_name}, first set SeedType to 'Point Cloud' using update_string_property. "
                            f"Available seed types: 'Point Cloud', 'Line', 'High Resolution Line Source', 'Point Source'.")}
                
                return {"error": (f"Sub-property '{sub_property_name}' not found on {name}. "
                        f"Current type: {current_type}. "
                        f"Available sub-properties: {available_attrs[:10]}")}
            
            setattr(parent_prop, sub_property_name, sub_property_value)
            simple.UpdatePipeline(proxy=proxy)
            self.render()
            return {"name": self.get_proxy_name(proxy), "property": name, "sub_property": sub_property_name, "value": sub_property_value}
        except Exception as e:
            return {"error": str(e)}

    def list_existing_proxies(self):
        """Return the list of names of  proxies that you can be activated"""
        proxies = PXM.GetProxiesInGroup("sources")
        return [key[0] for key in proxies]

    def activate_proxy(self, proxy_name: str) -> dict:
        """Activate a proxy from its name so you can edit or update its properties."""
        name = self.match_name(proxy_name, self.list_existing_proxies())
        if name is None:
            return {"error": f"Could not find {proxy_name} inside the ParaView pipeline. The available options are {self.list_existing_proxies()}"}

        proxy_to_activate = simple.FindSource(name)
        if proxy_to_activate:
            self.update_active(proxy_to_activate)
            return {"name": name, "activated": True}

        self.update_active(None)
        return {"name": None, "activated": False}

    def reset_camera(self) -> dict:
        """Reset the camera so everything in the view will become visible."""
        self.app.reset_camera()
        return {"action": "reset_camera"}

    def focus_on(self, proxy_name: str) -> dict:
        """
        Focus the camera and visualization to a given proxy name that is part of the pipeline.
        This will also update the center of rotation to the center of that selected object.
        """
        name = self.match_name(proxy_name, self.list_existing_proxies())
        if name is None:
            return {"error": f"Could not find {proxy_name} inside the ParaView pipeline. The available options are {self.list_existing_proxies()}"}

        proxy_to_activate = simple.FindSource(name)
        if proxy_to_activate:
            view = simple.GetActiveView()
            bounds = proxy_to_activate.GetDataInformation().GetBounds()
            view.ResetCamera(*bounds, False, 0.9)
            center = [
                0.5 * (bounds[0] + bounds[1]),
                0.5 * (bounds[2] + bounds[3]),
                0.5 * (bounds[4] + bounds[5]),
            ]
            view.CenterOfRotation = center
            self.render()
            return {"name": name, "action": "focus", "center": center, "bounds": list(bounds)}

        return self.reset_camera()

    def available_fields(self) -> dict:
        """
        List all the fields available on the current proxy.
        The returned structure provide the name of the field as key and its location as value.
        """
        proxy = self.active_source

        if proxy is None:
            return {}

        results = {}
        location = "POINTS"
        for location in ["CELLS", "POINTS"]:
            data_info = (
                proxy.GetPointDataInformation()
                if location == "POINTS"
                else proxy.GetCellDataInformation()
            )
            for i in range(data_info.GetNumberOfArrays()):
                name = data_info.GetArray(i).GetName()
                results[name] = location

        return results

    def update_color(
        self,
        proxy_name: str | None = None,
        field_name: str | None = None,
        rgb: list[float] | None = None,
    ) -> dict:
        """
        Set the color to a proxy.

        If the proxy name is not provided, the active proxy will be used.
        The color can either be a field on the proxy or an actual color.
        When an actual color is provided, we expect the rgb value as 3 floating points between 0 and 1.
        The LLM should convert color names like 'red', 'green', 'blue' to the floating points value for rgb before calling this tool.
        When a field name is provided instead of a color, the field_name parameter of this tool should be used instead of the rgb one.
        
        Returns:
            dict with 'name' (proxy name), 'field' or 'rgb', or 'error'
        """

        print("update_color =>", f"'{proxy_name=}'", f"'{field_name=}'", f"'{rgb=}'")
        active_source = self.active_source
        actual_proxy_name = proxy_name
        if proxy_name is not None:
            self.activate_proxy(proxy_name)
            if self.active_source is None:
                actual_proxy_name = "the active proxy"
                self.update_active(active_source)
        else:
            actual_proxy_name = "the active proxy"

        rep = self.active_representation
        if rep is None:
            return {"error": "Please create or activate a proxy before changing its color using a field name or color name"}

        if rgb is None and field_name is None:
            return {"error": "Please provide either a color or a field name to color by."}

        if rgb is not None and field_name is not None:
            return {"error": "Please provide either a color or a field name to color by but not both at the same time."}

        if rgb is not None:
            rep.Set(
                AmbientColor=rgb,
                DiffuseColor=rgb,
            )
            self.render()
            return {"name": actual_proxy_name, "rgb": rgb}

        if field_name is not None:
            field_mapping = self.available_fields()
            valid_name = self.match_name(field_name, field_mapping.keys())
            if valid_name is None:
                return {"error": f"Could not find field {field_name} in {list(field_mapping)}"}
            
            # Hide ALL scalar bars in the view first (clean slate)
            view = simple.GetActiveView()
            if view:
                # Get all lookup tables and hide their scalar bars
                for src_name, src in simple.GetSources().items():
                    try:
                        disp = simple.GetDisplayProperties(src, view)
                        if disp and hasattr(disp, 'LookupTable') and disp.LookupTable:
                            sb = simple.GetScalarBar(disp.LookupTable, view)
                            if sb:
                                sb.Visibility = 0
                    except:
                        pass
            
            # Apply new color
            simple.ColorBy(rep, (field_mapping[valid_name], valid_name))
            
            # Rescale color range and show new scalar bar
            rep.RescaleTransferFunctionToDataRange(True, False)
            if view:
                rep.SetScalarBarVisibility(view, True)
            
            self.render()
            return {"name": actual_proxy_name, "field": valid_name, "location": field_mapping[valid_name]}

        return {"error": "Not possible"}

    def update_representation(
        self, representation_type: str, proxy_name: str | None = None
    ) -> dict:
        """
        Update the representation of a proxy by providing its name and new representation type.
        If the proxy name is not provided, the active proxy will be used.
        The available set of representation types are: '3D Glyphs', 'Feature Edges', 'Outline', 'Point Gaussian', 'Points', 'Surface', 'Surface LIC', 'Surface With Edges', 'Wireframe'
        """
        allowed_reps = [
            "3D Glyphs",
            "Feature Edges",
            "Outline",
            "Point Gaussian",
            "Points",
            "Surface",
            "Surface LIC",
            "Surface With Edges",
            "Wireframe",
        ]
        valid_rep_type = self.match_name(representation_type, allowed_reps)
        if valid_rep_type is None:
            return {"error": f"The representation type '{representation_type}' is not valid. Please choose one among those {allowed_reps}"}

        proxy = self.get_proxy_from_name(proxy_name)
        if proxy is None:
            return {"error": f"Could not find a proxy with name {proxy_name}"}
        rep = self.get_representation(proxy)

        if rep is None:
            return {"error": "Please create or activate a proxy before changing its representation type"}

        rep.SetRepresentationType(valid_rep_type)
        self.render()
        name = self.get_proxy_name(proxy)
        return {"name": name, "representation": valid_rep_type}

    def rename(self, new_name: str, old_name: str | None = None) -> dict:
        """Rename a proxy by proving its new name. Optionally you can provide its original name."""
        print(f"rename '{old_name}' => '{new_name}")
        proxy = self.get_proxy_from_name(old_name)
        if proxy is None:
            return {"error": "Could not find the proxy to rename"}

        if new_name is None:
            return {"error": "You forgot to provide the new name of the proxy"}

        name = self.get_proxy_name(proxy)
        proxy.Rename(new_name)
        self.pipeline_changed()
        return {"old_name": name, "new_name": new_name}

    def show_or_hide(self, action: str, proxy_name: str | None) -> dict:
        """
        Update the visibility of a proxy in the pipeline by either asking to show or hide it by its name.
        If a name is not provided, we will perform the action on the active proxy.
        The value set to the action parameter must only be 'hide' or 'show'.
        """
        print(f"show_or_hide '{action}' on '{proxy_name}'")
        # Look the proxy up without activating it: activation makes the app fetch a
        # representation, which fails for sources that cannot be shown in this view.
        proxy = self.active_source
        if proxy_name is not None:
            match = self.match_name(proxy_name, self.list_existing_proxies())
            if match is None:
                return {"error": f"Could not find {proxy_name} inside the ParaView pipeline. The available options are {self.list_existing_proxies()}"}
            proxy = simple.FindSource(match)

        if proxy is None:
            return {"error": "Could not find a proxy to show or hide"}

        name = self.get_proxy_name(proxy)

        if action == "hide":
            simple.Hide(proxy, self.active_view)
            self.pipeline_changed()
            self.render()
            return {"name": name, "visible": False}

        if action == "show":
            try:
                simple.Show(proxy, self.active_view)
            except RuntimeError as e:
                return {"error": f"{name} cannot be shown in this view: {e}"}
            self.pipeline_changed()
            self.render()
            return {"name": name, "visible": True}

        return {"error": f"Unknown action '{action}'. Use 'show' or 'hide'."}
