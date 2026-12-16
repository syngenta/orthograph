{{ fullname | escape | underline }}

.. currentmodule:: {{ module }}

.. autoclass:: {{ objname }}

{% set methods = methods | select('in', project_members[fullname]) | list %}
{% set attributes = attributes | select('in', project_members[fullname]) | list %}
{% if '__init__' in methods %}
   .. automethod:: __init__
{% endif %}
{% for item in ['__init_subclass__', '__hash__'] if item in project_members[fullname] %}
   .. automethod:: {{ item }}

{% endfor %}

{% if methods %}
   .. rubric:: Methods

   .. autosummary::
{% for item in methods %}
      ~{{ name }}.{{ item }}
{% endfor %}

{% for item in methods if item != '__init__' %}
   .. automethod:: {{ item }}

{% endfor %}
{% endif %}
{% if attributes %}
   .. rubric:: Attributes

   .. autosummary::
{% for item in attributes %}
      ~{{ name }}.{{ item }}
{% endfor %}

{% for item in attributes %}
   .. autoattribute:: {{ item }}

{% endfor %}
{% endif %}
