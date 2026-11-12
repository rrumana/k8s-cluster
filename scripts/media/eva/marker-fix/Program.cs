// Scope the CephFS concurrent-marker fix to BaseApplicationPaths. Data files,
// database locking and all other FileHelper.CreateEmpty callers are unchanged.
using System.Security.Cryptography;
using Mono.Cecil;
using Mono.Cecil.Cil;

if (args.Length != 3)
    throw new ArgumentException("Supply the original implementation, extensions and output DLL paths");
const string expected = "7d5d3c328fde0a13c39f48600fef5f8ccbd8f563dea4d9b3e9e6187afab31690";
if (Convert.ToHexStringLower(SHA256.HashData(File.ReadAllBytes(args[0]))) != expected)
    throw new InvalidOperationException("The pinned Jellyfin assembly changed; review the marker patch before rebuilding");
using var module = ModuleDefinition.ReadModule(args[0]);
using var extensions = ModuleDefinition.ReadModule(args[1]);
var type = module.GetType("Emby.Server.Implementations.AppBase.BaseApplicationPaths");
var original = type.Methods.Single(m => m.Name == "CheckOrCreateMarker");
var call = original.Body.Instructions.Single(i => i.OpCode == OpCodes.Call
    && i.Operand is MethodReference m && m.DeclaringType.FullName == "Jellyfin.Extensions.FileHelper"
    && m.Name == "CreateEmpty");
var oldHelper = extensions.GetType("Jellyfin.Extensions.FileHelper").Methods.Single(m => m.Name == "CreateEmpty");
var open = oldHelper.Body.Instructions.Select(i => i.Operand).OfType<MethodReference>()
    .Single(m => m.DeclaringType.FullName == "System.IO.File" && m.Name == "OpenHandle");
var dispose = oldHelper.Body.Instructions.Select(i => i.Operand).OfType<MethodReference>()
    .Single(m => m.Name == "Dispose" && m.Parameters.Count == 0);
if (open.Parameters.Count != 6)
    throw new InvalidOperationException("Unexpected File.OpenHandle signature");
var helper = new MethodDefinition("CreateSharedMarker", MethodAttributes.Private | MethodAttributes.Static,
                                  module.TypeSystem.Void);
helper.Parameters.Add(new ParameterDefinition("path", ParameterAttributes.None, module.TypeSystem.String));
type.Methods.Add(helper);
var il = helper.Body.GetILProcessor();
il.Append(il.Create(OpCodes.Ldarg_0));
il.Append(il.Create(OpCodes.Ldc_I4, (int)FileMode.OpenOrCreate));
il.Append(il.Create(OpCodes.Ldc_I4, (int)FileAccess.ReadWrite));
il.Append(il.Create(OpCodes.Ldc_I4, (int)(FileShare.ReadWrite | FileShare.Delete)));
il.Append(il.Create(OpCodes.Ldc_I4_0)); // FileOptions.None
il.Append(il.Create(OpCodes.Ldc_I8, 0L)); // no preallocation
il.Append(il.Create(OpCodes.Call, module.ImportReference(open)));
il.Append(il.Create(OpCodes.Callvirt, module.ImportReference(dispose)));
il.Append(il.Create(OpCodes.Ret));
helper.Body.MaxStackSize = 8;
call.Operand = helper;
module.Write(args[2], new WriterParameters { DeterministicMvid = true, Timestamp = 1 });
Console.WriteLine("Patched only cache/directory marker creation to shared OpenOrCreate.");
