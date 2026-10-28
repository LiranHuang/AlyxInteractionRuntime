"""Arsenal business plugin package.

The configured loader imports :mod:`plugins.arsenal.plugin` directly.  Keep the
package initializer free of eager plugin imports so business submodules can be
used by the plugin's operator tools without a circular package bootstrap.
"""
