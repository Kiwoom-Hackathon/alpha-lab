"""Claude Desktop stdio adapter. Only connects to the local Alpha Lab server."""
import asyncio

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server


async def main():
    async with streamable_http_client("http://127.0.0.1:8000/mcp") as (read, write, _):
        async with ClientSession(read, write) as client:
            info = await client.initialize()
            server = Server("alpha-lab", instructions=info.instructions)

            @server.list_tools()
            async def tools():
                return (await client.list_tools()).tools

            @server.call_tool()
            async def call(name, arguments):
                return await client.call_tool(name, arguments)

            async with stdio_server() as (incoming, outgoing):
                await server.run(incoming, outgoing, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
