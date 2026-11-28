import html
import xml.etree.ElementTree as ET

import folium
import geopandas as gpd
import ipywidgets as widgets
import pandas as pd
import requests
from IPython.display import clear_output, display
from shapely.geometry import box

# ============================================================
# SETTINGS
# ============================================================

WFS_URL = "https://opendata.maps.vic.gov.au/geoserver/wfs"
WFS_VERSION = "2.0.0"

# Prevent extremely large result lists from slowing down the widget.
MAX_SEARCH_RESULTS = 200

# Allow longer descriptions to display in pandas tables.
pd.set_option("display.max_colwidth", 300)


# ============================================================
# XML HELPER FUNCTIONS
# ============================================================

def local_name(tag):
    """
    Remove an XML namespace from a tag.

    Example:

    {http://www.opengis.net/wfs/2.0}FeatureType

    becomes:

    FeatureType
    """
    return tag.rsplit("}", 1)[-1]


def direct_child_text(element, possible_names):
    """
    Find a direct child XML element and return its text.

    possible_names may be one name:

        "Title"

    or several possible names:

        ["DefaultCRS", "DefaultSRS", "SRS"]
    """
    if isinstance(possible_names, str):
        possible_names = [possible_names]

    for child in element:
        child_name = local_name(child.tag)

        if child_name in possible_names and child.text:
            return child.text.strip()

    return None


def descendant_texts(element, wanted_name):
    """
    Find every descendant element with a particular name.

    This is used to collect keywords.
    """
    values = []

    for child in element.iter():
        if local_name(child.tag) == wanted_name and child.text:
            value = child.text.strip()

            if value and value not in values:
                values.append(value)

    return values


def get_metadata_url(feature_type):
    """
    Find the first metadata URL advertised for a layer.

    Some layers may not provide one.
    """
    for element in feature_type.iter():
        if local_name(element.tag) != "MetadataURL":
            continue

        # A metadata link is often stored in an xlink:href attribute.
        for attribute_name, attribute_value in element.attrib.items():
            if (
                local_name(attribute_name) == "href"
                and attribute_value
            ):
                return attribute_value.strip()

        # Some servers place the URL directly inside the element.
        if (
            element.text
            and element.text.strip().startswith("http")
        ):
            return element.text.strip()

    return None


def get_wgs84_bounds(feature_type):
    """
    Return the layer's approximate geographic bounds.

    Output order:

        min_longitude,
        min_latitude,
        max_longitude,
        max_latitude

    Returns None when no suitable bounding box is advertised.
    """
    for element in feature_type.iter():
        element_name = local_name(element.tag)

        # Standard WFS 2.0 form
        if element_name == "WGS84BoundingBox":
            lower_corner = direct_child_text(
                element,
                "LowerCorner",
            )

            upper_corner = direct_child_text(
                element,
                "UpperCorner",
            )

            if lower_corner and upper_corner:
                min_lon, min_lat = map(
                    float,
                    lower_corner.split(),
                )

                max_lon, max_lat = map(
                    float,
                    upper_corner.split(),
                )

                return (
                    min_lon,
                    min_lat,
                    max_lon,
                    max_lat,
                )

        # Older WFS form
        if element_name == "LatLongBoundingBox":
            try:
                return (
                    float(element.attrib["minx"]),
                    float(element.attrib["miny"]),
                    float(element.attrib["maxx"]),
                    float(element.attrib["maxy"]),
                )

            except (KeyError, TypeError, ValueError):
                pass

    return None


# ============================================================
# DOWNLOAD AND PARSE THE LAYER CATALOGUE
# ============================================================

def fetch_layer_catalogue():
    """
    Download GetCapabilities and convert its layer descriptions
    into a pandas DataFrame.
    """
    response = requests.get(
        WFS_URL,
        params={
            "service": "WFS",
            "version": WFS_VERSION,
            "request": "GetCapabilities",
        },
        timeout=120,
    )

    response.raise_for_status()

    try:
        root = ET.fromstring(response.content)

    except ET.ParseError as error:
        raise RuntimeError(
            "The capabilities response was not valid XML.\n\n"
            f"Response preview:\n{response.text[:1000]}"
        ) from error

    records = []

    for element in root.iter():
        if local_name(element.tag) != "FeatureType":
            continue

        name = direct_child_text(element, "Name")

        # A WFS layer must have a machine-readable name.
        if not name:
            continue

        title = (
            direct_child_text(element, "Title")
            or name
        )

        abstract = direct_child_text(
            element,
            "Abstract",
        )

        default_crs = direct_child_text(
            element,
            [
                "DefaultCRS",
                "DefaultSRS",
                "SRS",
            ],
        )

        keywords = descendant_texts(
            element,
            "Keyword",
        )

        metadata_url = get_metadata_url(element)
        bounds = get_wgs84_bounds(element)

        record = {
            "name": name,
            "title": title,
            "abstract": abstract,
            "keywords": (
                ", ".join(keywords)
                if keywords
                else None
            ),
            "default_crs": default_crs,
            "metadata_url": metadata_url,
            "min_lon": None,
            "min_lat": None,
            "max_lon": None,
            "max_lat": None,
        }

        if bounds is not None:
            (
                record["min_lon"],
                record["min_lat"],
                record["max_lon"],
                record["max_lat"],
            ) = bounds

        records.append(record)

    catalogue = pd.DataFrame(records)

    if catalogue.empty:
        raise RuntimeError(
            "No WFS layers were found in the capabilities document."
        )

    catalogue = catalogue.sort_values(
        ["title", "name"],
        key=lambda column: (
            column
            .fillna("")
            .str.lower()
        ),
    ).reset_index(drop=True)

    # Combine fields into one searchable string.
    catalogue["search_text"] = (
        catalogue[
            [
                "title",
                "name",
                "abstract",
                "keywords",
            ]
        ]
        .fillna("")
        .agg(" ".join, axis=1)
        .str.lower()
    )

    return catalogue


# ============================================================
# DOWNLOAD A SMALL PREVIEW OF ONE LAYER
# ============================================================

def load_wfs_preview(
    layer_name,
    feature_count=500,
):
    """
    Download a limited number of actual features from one layer.

    The server is asked to return GeoJSON in EPSG:4326.
    """
    response = requests.get(
        WFS_URL,
        params={
            "service": "WFS",
            "version": WFS_VERSION,
            "request": "GetFeature",
            "typeNames": layer_name,
            "outputFormat": "application/json",
            "srsName": "EPSG:4326",
            "count": int(feature_count),
        },
        timeout=180,
    )

    response.raise_for_status()

    try:
        payload = response.json()

    except requests.JSONDecodeError as error:
        raise RuntimeError(
            "The server did not return GeoJSON. "
            "It may have returned an XML error message.\n\n"
            f"Response preview:\n{response.text[:1500]}"
        ) from error

    if payload.get("type") != "FeatureCollection":
        raise RuntimeError(
            "The response was JSON, but it was not a "
            "GeoJSON FeatureCollection.\n\n"
            f"Response preview:\n{str(payload)[:1500]}"
        )

    features = payload.get("features", [])

    # The request explicitly asked the server for EPSG:4326.
    gdf = gpd.GeoDataFrame.from_features(
        features,
        crs="EPSG:4326",
    )

    return gdf


# ============================================================
# GET THE CATALOGUE
# ============================================================

print("Downloading the Victorian WFS layer catalogue...")

layers_df = fetch_layer_catalogue()

print(
    f"Loaded {len(layers_df):,} layer descriptions."
)


# Save a local copy of the catalogue.
layers_df.drop(
    columns="search_text"
).to_csv(
    "vic_wfs_layer_catalogue.csv",
    index=False,
)

print(
    "Saved the catalogue as "
    "'vic_wfs_layer_catalogue.csv'."
)


# ============================================================
# CREATE THE NOTEBOOK CONTROLS
# ============================================================

search_box = widgets.Text(
    value="",
    placeholder=(
        "Try: road, water, vegetation, "
        "planning, geology..."
    ),
    description="Search:",
    layout=widgets.Layout(width="100%"),
)

result_count = widgets.HTML()

layer_select = widgets.Select(
    options=[],
    description="Layers:",
    rows=12,
    layout=widgets.Layout(width="100%"),
)

feature_count = widgets.IntSlider(
    value=500,
    min=50,
    max=2000,
    step=50,
    description="Preview:",
    continuous_update=False,
    readout_format="d",
    layout=widgets.Layout(width="100%"),
)

show_coverage_button = widgets.Button(
    description="Show coverage",
    icon="globe",
)

load_features_button = widgets.Button(
    description="Load feature preview",
    button_style="primary",
    icon="map",
)

description_output = widgets.HTML()

map_output = widgets.Output()


# ============================================================
# WIDGET HELPER FUNCTIONS
# ============================================================

def selected_row():
    """
    Return the catalogue row currently selected in the widget.
    """
    if layer_select.value is None:
        return None

    return layers_df.loc[int(layer_select.value)]


def update_description(*_):
    """
    Update the description panel when another layer is selected.
    """
    row = selected_row()

    if row is None:
        description_output.value = (
            "<p>No layer selected.</p>"
        )
        return

    title = html.escape(str(row["title"]))
    name = html.escape(str(row["name"]))

    if (
        pd.notna(row["abstract"])
        and str(row["abstract"]).strip()
    ):
        abstract_html = html.escape(
            str(row["abstract"])
        )
    else:
        abstract_html = (
            "<em>No description is stored in the "
            "WFS capabilities document.</em>"
        )

    if pd.notna(row["default_crs"]):
        crs = html.escape(
            str(row["default_crs"])
        )
    else:
        crs = "Not stated"

    if pd.notna(row["keywords"]):
        keywords = html.escape(
            str(row["keywords"])
        )
    else:
        keywords = "Not stated"

    metadata_link = ""

    if (
        pd.notna(row["metadata_url"])
        and str(row["metadata_url"]).strip()
    ):
        url = html.escape(
            str(row["metadata_url"]),
            quote=True,
        )

        metadata_link = (
            f'<p><a href="{url}" target="_blank">'
            "Open full metadata record"
            "</a></p>"
        )

    description_output.value = f"""
    <div style="
        border: 1px solid #d0d0d0;
        border-radius: 8px;
        padding: 12px;
        margin-top: 8px;
    ">
        <h3 style="margin-top: 0;">
            {title}
        </h3>

        <p>
            <strong>WFS name:</strong>
            <code>{name}</code>
        </p>

        <p>{abstract_html}</p>

        <p>
            <strong>Default CRS:</strong>
            {crs}
        </p>

        <p>
            <strong>Keywords:</strong>
            {keywords}
        </p>

        {metadata_link}
    </div>
    """


def update_search_results(*_):
    """
    Search titles, technical names, abstracts and keywords.
    """
    query = search_box.value.strip().lower()

    if query:
        matching = layers_df[
            layers_df["search_text"].str.contains(
                query,
                case=False,
                regex=False,
                na=False,
            )
        ]
    else:
        matching = layers_df

    shown = matching.head(MAX_SEARCH_RESULTS)

    options = []

    for index, row in shown.iterrows():
        label = (
            f"{row['title']}  "
            f"[{row['name']}]"
        )

        # The visible value is the label.
        # The stored value is the DataFrame row number.
        options.append(
            (label, int(index))
        )

    layer_select.options = options

    if options:
        layer_select.value = options[0][1]
    else:
        layer_select.value = None

    if len(matching) > MAX_SEARCH_RESULTS:
        result_count.value = (
            f"<b>{len(matching):,}</b> matches; "
            f"showing the first "
            f"{MAX_SEARCH_RESULTS}. Refine the "
            "search to narrow the list."
        )
    else:
        result_count.value = (
            f"<b>{len(matching):,}</b> "
            "matching layers."
        )

    update_description()


# ============================================================
# SHOW THE ADVERTISED COVERAGE RECTANGLE
# ============================================================

def show_coverage(_):
    row = selected_row()

    with map_output:
        clear_output(wait=True)

        if row is None:
            print("Select a layer first.")
            return

        required_coordinates = [
            "min_lon",
            "min_lat",
            "max_lon",
            "max_lat",
        ]

        if any(
            pd.isna(row[column])
            for column in required_coordinates
        ):
            print(
                "This layer does not advertise "
                "a WGS84 bounding box."
            )
            return

        if (
            pd.notna(row["abstract"])
            and str(row["abstract"]).strip()
        ):
            description = str(row["abstract"])
        else:
            description = "No stored description"

        coverage = gpd.GeoDataFrame(
            [
                {
                    "title": row["title"],
                    "name": row["name"],
                    "description": description,
                    "geometry": box(
                        row["min_lon"],
                        row["min_lat"],
                        row["max_lon"],
                        row["max_lat"],
                    ),
                }
            ],
            geometry="geometry",
            crs="EPSG:4326",
        )

        print(
            "This rectangle shows the layer's "
            "advertised extent, not its actual features."
        )

        coverage_map = coverage.explore(
            tiles="OpenStreetMap",
            tooltip=[
                "title",
                "name",
            ],
            popup=[
                "title",
                "name",
                "description",
            ],
            style_kwds={
                "fillOpacity": 0.12,
                "weight": 3,
            },
            height=550,
        )

        display(coverage_map)


# ============================================================
# LOAD AND MAP ACTUAL FEATURES
# ============================================================

def load_features(_):
    row = selected_row()

    with map_output:
        clear_output(wait=True)

        if row is None:
            print("Select a layer first.")
            return

        print(
            f"Loading up to "
            f"{feature_count.value:,} features from:"
        )

        print(row["name"])

        try:
            preview = load_wfs_preview(
                row["name"],
                feature_count=feature_count.value,
            )

        except Exception as error:  # noqa: BLE001 - report any preview failure to the user
            print(
                "\nThe preview could not be loaded:"
            )
            print(
                f"{type(error).__name__}: {error}"
            )
            return

        if preview.empty:
            print(
                "The server returned no features "
                "for this preview request."
            )
            return

        print(
            f"Returned {len(preview):,} records."
        )

        # Some records could have no geometry.
        mapped = preview[
            preview.geometry.notna()
        ].copy()

        if not mapped.empty:
            print("\nGeometry types:")

            print(
                mapped.geometry
                .geom_type
                .value_counts()
                .to_string()
            )

        print("\nFirst ten records:")

        display(
            preview.head(10)
        )

        if mapped.empty:
            print(
                "The returned records do not "
                "contain mappable geometry."
            )
            return

        non_geometry_columns = [
            column
            for column in mapped.columns
            if column != mapped.geometry.name
        ]

        # Limit popups to the first eight fields so they
        # do not become excessively large.
        popup_columns = non_geometry_columns[:8]

        preview_map = mapped.explore(
            tiles="OpenStreetMap",
            tooltip=(
                popup_columns
                if popup_columns
                else False
            ),
            popup=(
                popup_columns
                if popup_columns
                else False
            ),
            name=str(row["title"]),
            height=550,
        )

        folium.LayerControl().add_to(
            preview_map
        )

        display(preview_map)


# ============================================================
# CONNECT THE CONTROLS TO THE FUNCTIONS
# ============================================================

search_box.observe(
    update_search_results,
    names="value",
)

layer_select.observe(
    update_description,
    names="value",
)

show_coverage_button.on_click(
    show_coverage
)

load_features_button.on_click(
    load_features
)


# Fill the list before displaying the interface.
update_search_results()


# ============================================================
# DISPLAY THE EXPLORER
# ============================================================

display(
    widgets.VBox(
        [
            widgets.HTML(
                "<h2>Victorian WFS Layer Browser</h2>"
            ),
            search_box,
            result_count,
            layer_select,
            description_output,
            feature_count,
            widgets.HBox(
                [
                    show_coverage_button,
                    load_features_button,
                ]
            ),
            map_output,
        ]
    )
)
