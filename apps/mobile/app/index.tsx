import { useEffect, useState } from 'react';
import { ActivityIndicator, ScrollView, Text, View, Pressable, Linking, StyleSheet } from 'react-native';
import { Link } from 'expo-router';
// For a physical phone set EXPO_PUBLIC_API_URL to your computer's LAN IP (never localhost).
const API = process.env.EXPO_PUBLIC_API_URL || 'http://localhost:8000';
type Day = {date:string;screenshot_weekday:string;places:string[];overnight?:string;fixed?:string[]};
type Trip = {start_date:string;end_date:string;days:Day[];verification_status:string};
type Issue = {date:string;code:string;provided:string;actual:string};
export default function Home(){
 const [trip,setTrip]=useState<Trip|null>(null);const [issues,setIssues]=useState<Issue[]>([]);const [error,setError]=useState('');
 useEffect(()=>{Promise.all([fetch(`${API}/v1/trips/pilot`).then(r=>{if(!r.ok)throw Error('Trip request failed');return r.json()}),fetch(`${API}/v1/trips/pilot/validation`).then(r=>r.json())]).then(([t,v])=>{setTrip(t);setIssues(v.issues)}).catch(e=>setError(String(e)))},[]);
 return <ScrollView style={s.page} contentContainerStyle={s.content}>
 <Text style={s.title}>Southwest Road Trip</Text><Text style={s.subtitle}>October 21–27, 2026 · Nevada / Utah / Arizona</Text>
 <View style={s.warning}><Text style={s.warningText}>Pilot itinerary · travel times, access, and bookings are not independently verified.</Text></View>
 <Link href="/sos" asChild><Pressable accessibilityRole="button" style={s.sos}><Text style={s.sosText}>Emergency help / SOS</Text></Pressable></Link>
 {!!error&&<Text style={s.error}>Cannot reach API: {error}. Check EXPO_PUBLIC_API_URL and server connection.</Text>}
 {!trip&&!error&&<ActivityIndicator/>}
 {trip?.days.map((d,i)=><View key={d.date} style={s.card}>
 <Text style={s.day}>Day {i+1} · {d.date}</Text>
 <Text style={s.text}>{d.places.join(' → ')}</Text>
 {!!d.overnight&&<Text style={s.small}>Overnight: {d.overnight}</Text>}
 {!!d.fixed?.length&&<Text style={s.small}>Protected events: {d.fixed.join('; ')}</Text>}
 {issues.filter(x=>x.date===d.date).map(x=><Text key={x.code} style={s.error}>Date check: screenshot says {x.provided}; calendar says {x.actual}.</Text>)}
 </View>)}
 <Text style={s.small}>Conversational planning and approved replanning are under development; unverified proposals cannot be committed.</Text>
 </ScrollView>;
}
const s=StyleSheet.create({page:{flex:1,backgroundColor:'#081522'},content:{padding:20,paddingBottom:50},title:{fontSize:28,fontWeight:'700',color:'#fff'},subtitle:{color:'#b5c8d7',marginTop:8,marginBottom:18},warning:{backgroundColor:'#463b19',padding:14,borderRadius:10,marginBottom:14},warningText:{color:'#ffe6a0'},sos:{backgroundColor:'#b32632',padding:16,borderRadius:10,marginBottom:18},sosText:{color:'#fff',fontSize:18,fontWeight:'700',textAlign:'center'},card:{backgroundColor:'#14283b',padding:16,borderRadius:12,marginBottom:12},day:{color:'#87c9ff',fontWeight:'700',fontSize:17,marginBottom:8},text:{color:'#fff',lineHeight:23},small:{color:'#a7b7c6',marginTop:8},error:{color:'#ffb3b3',marginTop:8}});
