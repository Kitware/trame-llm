from contextlib import suppress

from paraview import servermanager, simple

PXM = servermanager.ProxyManager()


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
        
        # Map Python names to XML names (ParaView internal names differ)
        filter_xml_map = {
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
        }
        
        pxm = servermanager.ProxyManager()
        compatible = []
        
        for py_name, xml_name in filter_xml_map.items():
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

    def create(self, proxy_name: str, input_proxy: str = None, hide_others: bool = False) -> dict:
        """
        Add or create a new source or filter into ParaView using one of the available sources or filters.
        
        Args:
            proxy_name: Name of the source or filter to create (e.g., "StreamTracer", "Slice")
            input_proxy: Optional name of proxy to use as Input. If not specified, uses active source.
            hide_others: If True, hide all other proxies when creating the filter (default: False)
        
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
        Update a array property using its given name and value using the currently active proxy.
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
        if proxy_name is not None:
            self.activate_proxy(proxy_name)

        if self.active_source is None:
            return {"error": "Could not find a proxy to activate"}

        proxy = self.active_source
        name = self.get_proxy_name(proxy)

        if action == "hide":
            simple.Hide(proxy)
            self.pipeline_changed()
            self.render()
            return {"name": name, "visible": False}

        if action == "show":
            simple.Show(self.active_source)
            self.pipeline_changed()
            self.render()
            return {"name": name, "visible": True}

        return {"error": f"Unknown action '{action}'. Use 'show' or 'hide'."}
