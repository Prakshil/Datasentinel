"""
Factory for creating AutoGen FunctionTools from ProfilingReportReaderTool.

This module provides a factory class that wraps ProfilingReportReaderTool methods
as AutoGen FunctionTools, enabling agents to read and consume JSON profiling reports.
"""

from autogen_core.tools import FunctionTool

from agent.tool.ProfilingReportReaderTool import ProfilingReportReaderTool


class ProfilingReportReaderToolFactory:
    """
    Factory class to create AutoGen FunctionTools for ProfilingReportReaderTool methods.
    
    This factory wraps the ProfilingReportReaderTool methods to make them available
    as tools that can be used by AutoGen agents.
    """
    
    def __init__(self, reports_dir: str = "ge_reports"):
        """
        Initialize the factory with a ProfilingReportReaderTool instance.
        
        Args:
            reports_dir (str): Default directory path for reading reports
        """
        self.reader_instance = ProfilingReportReaderTool(reports_dir=reports_dir)
    
    def create_read_tool(self):
        """
        Create an AutoGen FunctionTool wrapping the ProfilingReportReaderTool.read_json_report method.
        
        This tool allows agents to read JSON profiling reports and receive them as formatted strings.
        
        Returns:
            FunctionTool: AutoGen tool for reading JSON profiling reports
        """
        try:
            return FunctionTool(
                self.reader_instance.read_json_report,
                description="""Read a JSON profiling report and return it as a string. 
                Accepts a file path (absolute or relative to reports directory) and reads 
                the JSON content, returning it as a formatted string that can be analyzed. 
                Supports pretty printing for better readability. Returns the full JSON content 
                along with metadata about the file.""",
                strict=True
            )
        except ImportError as exc:
            raise ImportError(
                "autogen-core is required. Install with: pip install autogen-core"
            ) from exc
